<#
.SYNOPSIS
    Checks read-only Tunnelflight API endpoints and records sanitized summaries.

.PARAMETER Username
    Tunnelflight username. Prompts when omitted.

.PARAMETER LogFile
    New destination for HTTP status, JSON shape and record-count summaries only.
    Defaults to a timestamped filename. Existing paths are refused so an old
    response dump cannot be mistaken for a sanitized summary.

.NOTES
    The password is requested securely and is never a command-line argument.
    Responses, credentials, tokens, account IDs and request URLs are not logged.
    HTTPS certificate validation remains enabled; redirects are not followed.
#>

param(
    [string]$Username,
    [string]$LogFile = ("tunnelflight_api_summary_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss_fff"))
)

$ErrorActionPreference = "Stop"
try {
    $LogFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($LogFile)
    $summaryFile = [IO.File]::Open($LogFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    $summaryFile.Dispose()
}
catch {
    Write-Host "Cannot create a new summary file. Choose a new writable -LogFile path."
    return
}
$baseUri = "https://api.tunnelflight.com"
$webSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$headers = @{
    "User-Agent" = "IBA-Tunnelflight-Diagnostics"
    "Accept" = "application/json"
}

function Write-Summary {
    param([string]$Message)
    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$timestamp`t$Message" | Out-File -FilePath $LogFile -Append
    Write-Host $Message
}

function Invoke-ApiCheck {
    param(
        [ValidateSet("Login", "Profile", "Notifications", "Public skills", "Flyer skill levels")]
        [string]$Operation,
        [string]$Path,
        [ValidateSet("GET", "POST")][string]$Method = "GET",
        [string]$Body
    )
    $request = @{
        Uri = "$baseUri$Path"
        Method = $Method
        Headers = $headers
        WebSession = $webSession
        TimeoutSec = 15
        MaximumRedirection = 0
        UseBasicParsing = $true
        ErrorAction = "Stop"
    }
    # PowerShell 7.4 split connection timeouts from stalled response reads.
    if ($PSVersionTable.PSVersion -ge [version]"7.4") {
        $request["OperationTimeoutSeconds"] = 15
    }
    if ($Method -eq "POST") {
        $request["Body"] = $Body
        $request["ContentType"] = "application/json"
    }
    try {
        $response = Invoke-WebRequest @request
    }
    catch {
        $status = "unavailable"
        if ($null -ne $_.Exception.Response) {
            $status = [string][int]$_.Exception.Response.StatusCode
        }
        Write-Summary "$Operation failed: HTTP status=$status. No response content recorded."
        return $null
    }
    $status = [int]$response.StatusCode
    if ($status -lt 200 -or $status -ge 300) {
        Write-Summary "$Operation failed: HTTP status=$status. No response content recorded."
        return $null
    }
    try {
        $items = @($response.Content | ConvertFrom-Json -ErrorAction Stop)
        if ($response.Content.TrimStart().StartsWith("[")) {
            $data = $items
        }
        elseif ($items.Count -gt 0) {
            $data = $items[0]
        }
        else {
            $data = $null
        }
    }
    catch {
        Write-Summary "$Operation failed: HTTP status=$status; invalid JSON."
        return $null
    }
    $shape = "object"
    $count = 1
    if ($null -eq $data) {
        $shape = "null"
        $count = 0
    }
    elseif ($data -is [array]) {
        $shape = "array"
        $count = $data.Count
    }
    elseif ($data -is [string]) {
        $shape = "string"
    }
    elseif ($data -is [bool]) {
        $shape = "boolean"
    }
    elseif ($data -is [ValueType]) {
        $shape = "number"
    }
    Write-Summary "$Operation completed: HTTP status=$status; JSON shape=$shape; records=$count."
    return [pscustomobject]@{ Data = $data; Headers = $response.Headers }
}

if ([string]::IsNullOrWhiteSpace($Username)) {
    $Username = Read-Host "IBA username"
}
if ([string]::IsNullOrWhiteSpace($Username)) {
    Write-Summary "No username supplied; checks stopped."
    return
}

$securePassword = Read-Host "IBA password" -AsSecureString
$passwordBuffer = [IntPtr]::Zero
$loginBody = $null
$loginJson = $null
$login = $null
$token = $null
$authorization = $null
$profile = $null
$memberId = $null
try {
    try {
        $passwordBuffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
        $loginBody = @{
            username = $Username.Trim().ToLowerInvariant()
            password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordBuffer)
            passcode = ""
            enable2fa = $false
            checkTwoFactor = $true
            passcodeOption = "email"
            device_platform = "android"
        }
        $loginJson = $loginBody | ConvertTo-Json -Compress
        $login = Invoke-ApiCheck -Operation "Login" -Path "/api/auth/login" -Method POST -Body $loginJson
    }
    finally {
        if ($passwordBuffer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordBuffer)
        }
        if ($null -ne $loginBody) {
            $loginBody["password"] = $null
        }
        $loginJson = $null
        $securePassword.Dispose()
    }
    if ($null -eq $login) {
        return
    }
    $token = $login.Data.token
    if (-not $token) { $token = $login.Data.access_token }
    if (-not $token) { $token = $login.Data.data.token }
    if (-not $token) { $token = $login.Data.data.access_token }
    if (-not $token) { $token = $login.Headers["token"] }
    $authorization = [string]$login.Headers["Authorization"]
    if (-not $token -and $authorization -match "^Bearer (.+)$") {
        $token = $Matches[1]
    }
    if ($token) {
        $headers["token"] = $token
    }
    $login = $null
    $profile = Invoke-ApiCheck -Operation "Profile" -Path "/api/account/profile/user"
    if ($null -eq $profile -or -not $profile.Data.member_id) {
        Write-Summary "Account identity could not be confirmed; checks stopped."
        return
    }
    $memberId = [Uri]::EscapeDataString([string]$profile.Data.member_id)
    $profile = $null
    $null = Invoke-ApiCheck -Operation "Notifications" -Path "/api/account/notifications/requests"
    $null = Invoke-ApiCheck -Operation "Public skills" -Path "/api/public/skills/"
    $null = Invoke-ApiCheck -Operation "Flyer skill levels" -Path "/api/account/dashboard/flyer-skills-levels/$memberId"
    Write-Summary "Read-only API checks finished."
}
finally {
    $headers.Remove("token")
    $token = $null
    $authorization = $null
    $login = $null
    $profile = $null
    $memberId = $null
    $webSession = $null
}
