"""Windows 사용자 전용 저장 위치의 읽기 전용 점검. ACL 자동 수정·폴더 생성 없음."""
import json
import os
import subprocess
import shutil
from pathlib import Path

# 사용자 입력을 PowerShell 코드에 삽입하지 않습니다. 환경변수 전체를 열거하지 않습니다.
ACL_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$profile = [Environment]::GetFolderPath([Environment+SpecialFolder]::UserProfile)
$local = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
if ([string]::IsNullOrWhiteSpace($local) -or $local.StartsWith('\\')) { throw 'Local storage path required' }
$target = Join-Path $local 'AIBlogAutomation\documents'
$items = @()
$node = [System.IO.DirectoryInfo]::new($target)
while ($null -ne $node) {
    if ($node.Exists) {
        $acl = Get-Acl -LiteralPath $node.FullName
        $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
        $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
        $rules = @($acl.Access | ForEach-Object {
            [PSCustomObject]@{
                sid = $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
                rights = [long]$_.FileSystemRights
                allow = ($_.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow)
                inherited = $_.IsInherited
                inheritance_flags = $_.InheritanceFlags.ToString()
                inherit_only = (($_.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0)
            }
        })
        $items += [PSCustomObject]@{path=$node.FullName; owner_sid=$owner; protected=$acl.AreAccessRulesProtected; dacl_present=($null -ne $raw.DiscretionaryAcl); reparse=(($node.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0); rules=$rules}
    }
    $node = $node.Parent
}
[PSCustomObject]@{user=$identity.Name; user_sid=$identity.User.Value; group_sids=@($identity.Groups | ForEach-Object {$_.Value}); profile=$profile; local_appdata=$local; target=$target; target_exists=(Test-Path -LiteralPath $target -PathType Container); nodes=$items} | ConvertTo-Json -Depth 7 -Compress
'''


def inspect_storage():
    if os.name != 'nt':
        return {'safe':False, 'reason':'Windows ACL 검사가 필요한 실행 환경입니다.'}
    try:
        shell = shutil.which('pwsh.exe') or shutil.which('powershell.exe')
        if shell is None:
            return {'safe':False,'reason':'ACL 조회에 필요한 PowerShell이 없습니다.'}
        result = subprocess.run([shell,'-NoProfile','-NonInteractive','-Command',ACL_SCRIPT],
            capture_output=True,encoding='utf-8',timeout=20,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode != 0:
            return {'safe':False,'reason':'Windows 소유자·ACL 조회 실패. 원본 오류 및 환경변수는 출력하지 않습니다.'}
        return evaluate_storage(json.loads(result.stdout))
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return {'safe':False,'reason':'Windows 저장 경로를 확인할 수 없습니다.'}


def evaluate_storage(info):
    """명시적 허용 목록을 사용하는 보수적 DACL 검사. 유효 권한 계산의 대체가 아닙니다."""
    problems=[]
    try:
        if type(info) is not dict or type(info.get('target_exists')) is not bool or type(info.get('nodes')) is not list:
            raise ValueError('invalid ACL report')
        for name in ('user','user_sid','profile','local_appdata','target'):
            if type(info.get(name)) is not str or not info[name]: raise ValueError('invalid identity/path')
        profile=Path(info['profile']).absolute()
        local=Path(info['local_appdata']).absolute()
        target=Path(info['target']).absolute()
        if not local.is_relative_to(profile) or target != local/'AIBlogAutomation'/'documents':
            problems.append('저장 경로가 현재 사용자 프로필의 지정 후보 위치가 아닙니다.')
        if 'codexsandbox' in info['user'].lower():
            problems.append('제한된 Codex 샌드박스 계정입니다. 실제 Windows 사용자 PowerShell에서 점검해야 합니다.')
        trusted={info['user_sid'],'S-1-5-18','S-1-5-32-544',
                 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'}
        owners=trusted
        # 전체 쓰기/추가/속성/삭제/DACL/소유권 변경 및 generic write/all
        write_mask=2|4|16|64|256|65536|262144|524288|0x40000000|0x10000000
        ancestor_mask=64|65536|262144|524288|0x10000000
        expected={target,*target.parents}
        if any(path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()) for path in expected):
            problems.append('저장 위치 또는 상위 경로에 링크/정션이 있습니다.')
        observed=set()
        reports=[]
        for node in info['nodes']:
            if type(node) is not dict or type(node.get('rules')) is not list:
                raise ValueError('invalid ACL node')
            for name in ('protected','reparse','dacl_present'):
                if type(node.get(name)) is not bool: raise ValueError('invalid ACL flags')
            path=Path(node['path']).absolute()
            if path not in expected: raise ValueError('unexpected path')
            observed.add(path)
            in_profile=path==profile or path.is_relative_to(profile)
            if node['reparse']: problems.append('저장 위치 또는 상위 경로에 재분석 지점이 있습니다.')
            if not node['dacl_present']: problems.append('제한 없는 NULL DACL 경로가 있습니다: '+str(path))
            if node['owner_sid'] not in owners:
                problems.append('신뢰 목록 외 소유자의 경로가 있습니다: '+str(path))
            risky=[]
            for rule in node['rules']:
                if type(rule) is not dict or type(rule.get('rights')) is not int or type(rule.get('sid')) is not str:
                    raise ValueError('invalid ACL rule')
                if type(rule.get('allow')) is not bool or type(rule.get('inherit_only')) is not bool:
                    raise ValueError('invalid ACL rule flags')
                if not in_profile and rule['inherit_only']:
                    continue
                mask=int(rule['rights']) & 0xffffffff
                # CREATOR OWNER는 하위 객체 소유자에게만 적용되는 가상 SID입니다.
                creator=rule['sid']=='S-1-3-0' and rule['inherit_only']
                if rule['allow'] and rule['sid'] not in trusted and not creator and mask & (write_mask if in_profile else ancestor_mask):
                    risky.append(rule['sid'])
                if not rule['allow'] and rule['sid'] in ({info['user_sid']}|set(info.get('group_sids',[]))) and mask & write_mask:
                    problems.append('현재 실행 토큰에 쓰기 거부 규칙이 있습니다: '+str(path))
            if risky: problems.append('신뢰 목록 외 계정·그룹에 수정/경로 교체 권한이 있습니다: '+str(path))
            reports.append({'path':str(path),'owner_sid':node['owner_sid'],'inheritance_protected':node['protected'],
                            'untrusted_write_sids':sorted(set(risky)),'rules':node['rules']})
        # 존재하는 사용자 프로필·LocalAppData·모든 기존 상위 경로를 검사했는지 확인합니다.
        for path in expected:
            if path.exists() and path not in observed:
                problems.append('기존 경로의 ACL이 누락됐습니다: '+str(path))
        if profile not in observed or local not in observed: problems.append('프로필 또는 LocalAppData ACL이 없습니다.')
        return {'safe':not problems,'user':info['user'],'user_sid':info['user_sid'],'target':str(target),
                'target_exists':info['target_exists'],'nodes':reports,'problems':problems,
                'reason':'ACL 점검 통과' if not problems else '저장 경로 검증 실패. 자동 수정·생성·다운로드를 차단합니다.'}
    except (KeyError,TypeError,ValueError):
        return {'safe':False,'reason':'ACL 점검 응답 구조가 올바르지 않습니다.'}
