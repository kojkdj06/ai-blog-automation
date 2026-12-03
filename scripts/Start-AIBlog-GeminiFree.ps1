[CmdletBinding()]
param()

# Same launcher as Start-AIBlog.ps1, with only the Gemini free path open.
# Keys stay in the user's environment; this file never stores them.
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'Start-AIBlog.ps1') -GeminiFree
