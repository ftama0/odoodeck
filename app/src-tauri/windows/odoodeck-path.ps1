# Adds or removes the odoodeck CLI folder on the user's PATH. Run by the installer (windows/hooks.nsh).
# Edits the raw registry value, so %VARIABLES% in other entries stay unexpanded, and writes only on a change.
param(
    [Parameter(Mandatory)] [ValidateSet('add', 'remove')] [string]$Action,
    [Parameter(Mandatory)] [string]$Dir
)
$Dir = $Dir.TrimEnd('\')
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
try {
    $raw = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $parts = [System.Collections.Generic.List[string]]::new()
    foreach ($p in $raw -split ';') { if ($p.TrimEnd('\') -ne $Dir) { $parts.Add($p) } }
    if ($Action -eq 'add') {
        if ($parts.Count -and $parts[$parts.Count - 1] -eq '') { $parts[$parts.Count - 1] = $Dir } else { $parts.Add($Dir) }
    }
    $new = $parts -join ';'
    if ($new -ne $raw) { $key.SetValue('Path', $new, [Microsoft.Win32.RegistryValueKind]::ExpandString) }
} finally {
    $key.Close()
}
