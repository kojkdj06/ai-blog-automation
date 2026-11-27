"""Read Windows recovery ACLs without changing the storage permissions."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import msvcrt


_advapi = ctypes.WinDLL('advapi32', use_last_error=True)
_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
_Ptr = ctypes.c_void_p
_OutPtr = ctypes.POINTER(_Ptr)
_DWORD = wintypes.DWORD
_BOOL = wintypes.BOOL
_HANDLE = wintypes.HANDLE

# Data/attribute writes, DELETE_CHILD, DELETE, WRITE_DAC, WRITE_OWNER,
# GENERIC_ALL and GENERIC_WRITE.
_MODIFY = 0x500D0156
_OWNER_AND_DACL = 0x5
_FILE_OBJECT = 1
_INHERIT_ONLY = 0x8


def _bind(dll, name, result, *parameters):
    function = getattr(dll, name)
    function.argtypes = parameters
    function.restype = result
    return function


_get_process = _bind(_kernel, 'GetCurrentProcess', _HANDLE)
_close = _bind(_kernel, 'CloseHandle', _BOOL, _HANDLE)
_free = _bind(_kernel, 'LocalFree', _Ptr, _Ptr)
_open_token = _bind(_advapi, 'OpenProcessToken', _BOOL, _HANDLE, _DWORD, _OutPtr)
_token_info = _bind(_advapi, 'GetTokenInformation', _BOOL, _HANDLE, _DWORD, _Ptr,
                    _DWORD, ctypes.POINTER(_DWORD))
_string_sid = _bind(_advapi, 'ConvertSidToStringSidW', _BOOL, _Ptr, _OutPtr)
_get_named = _bind(_advapi, 'GetNamedSecurityInfoW', _DWORD, wintypes.LPCWSTR,
                   _DWORD, _DWORD, _OutPtr, _OutPtr, _OutPtr, _OutPtr, _OutPtr)
_get_handle = _bind(_advapi, 'GetSecurityInfo', _DWORD, _HANDLE,
                    _DWORD, _DWORD, _OutPtr, _OutPtr, _OutPtr, _OutPtr, _OutPtr)
_get_ace = _bind(_advapi, 'GetAce', _BOOL, _Ptr, _DWORD, _OutPtr)


class _Acl(ctypes.Structure):
    _fields_ = [('revision', wintypes.BYTE), ('reserved', wintypes.BYTE),
                ('size', wintypes.WORD), ('ace_count', wintypes.WORD),
                ('reserved2', wintypes.WORD)]


class _Ace(ctypes.Structure):
    _fields_ = [('kind', wintypes.BYTE), ('flags', wintypes.BYTE),
                ('size', wintypes.WORD), ('mask', _DWORD)]


def _sid(address):
    text = _Ptr()
    if not _string_sid(address, ctypes.byref(text)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.wstring_at(text)
    finally:
        _free(text)


@lru_cache(maxsize=1)
def _trusted_sids():
    token = _HANDLE()
    if not _open_token(_get_process(), 0x8, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = _DWORD()
        _token_info(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(size.value)
        if not _token_info(token, 1, buffer, len(buffer), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER begins with SID_AND_ATTRIBUTES, whose first field is the SID pointer.
        user = ctypes.cast(buffer, _OutPtr)[0]
        return frozenset((_sid(user), 'S-1-5-18', 'S-1-5-32-544'))
    finally:
        _close(token)


def require_private(*, path=None, fd=None):
    """Require a trusted owner and no broad write grants on this file or directory."""
    owner, dacl, descriptor = _Ptr(), _Ptr(), _Ptr()
    if fd is None:
        describe, target = _get_named, str(path)
    else:
        describe, target = _get_handle, msvcrt.get_osfhandle(fd)
    result = describe(target, _FILE_OBJECT, _OWNER_AND_DACL, ctypes.byref(owner),
                      None, ctypes.byref(dacl), None, ctypes.byref(descriptor))
    if result:
        raise ctypes.WinError(result)
    try:
        trusted = _trusted_sids()
        if not owner or not dacl or _sid(owner) not in trusted:
            raise PermissionError('Unsafe Windows recovery owner or missing DACL.')
        count = _Acl.from_address(dacl.value).ace_count
        for index in range(count):
            address = _Ptr()
            if not _get_ace(dacl, index, ctypes.byref(address)):
                raise ctypes.WinError(ctypes.get_last_error())
            ace = _Ace.from_address(address.value)
            if ace.kind in (1, 6, 10, 12):  # Deny ACEs cannot grant write access.
                continue
            # Reject an unfamiliar grant format rather than assume its SID layout.
            if ace.kind != 0 or ace.size < ctypes.sizeof(_Ace) + 8:
                raise PermissionError('Unsupported Windows recovery DACL entry.')
            if not ace.mask & _MODIFY:
                continue
            trustee = _sid(address.value + ctypes.sizeof(_Ace))
            # OWNER RIGHTS grants rights only to the already verified owner.
            # CREATOR OWNER is replaced with the creator on inheritance.
            owner_rule = trustee == 'S-1-3-4' or (trustee == 'S-1-3-0' and ace.flags & _INHERIT_ONLY)
            if trustee not in trusted and not owner_rule:
                raise PermissionError('Windows recovery DACL grants write access to another principal.')
    finally:
        _free(descriptor)
