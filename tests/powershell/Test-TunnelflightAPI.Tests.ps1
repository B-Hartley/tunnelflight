<#
.SYNOPSIS
    Runs deterministic offline checks of the optional API diagnostic helper.

.NOTES
    No account, network access or test framework is needed. Read-Host and
    Invoke-WebRequest are replaced with local functions while the real helper
    runs. Every request is inspected and only synthetic data is used.

    Run from the repository root:
    pwsh -NoLogo -NoProfile -NonInteractive -File tests/powershell/Test-TunnelflightAPI.Tests.ps1
#>

#Requires -Version 7.4

param(
    [string]$HelperPath = (Join-Path $PSScriptRoot "../../Test-TunnelflightAPI.ps1")
)

$ErrorActionPreference = "Stop"
$HelperPath = (Resolve-Path -LiteralPath $HelperPath).Path
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ("tunnelflight-offline-" + [Guid]::NewGuid().ToString("N"))
$null = New-Item -Path $testRoot -ItemType Directory
$script:Passed = 0
$global:TunnelflightTestState = $null
$global:TunnelflightPrivateValues = @(
    "synthetic.private.account",
    "synthetic-password-DO-NOT-LOG",
    "synthetic-token-DO-NOT-LOG",
    "synthetic-cookie-DO-NOT-LOG",
    "8249137605",
    "synthetic-profile-DO-NOT-LOG",
    "synthetic-error-DO-NOT-LOG",
    "https://api.tunnelflight.com"
)

function Assert-That {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) {
        throw "Assertion failed: $Message"
    }
}

function Assert-PrivateValuesAbsent {
    param([string]$Text)
    foreach ($value in $global:TunnelflightPrivateValues) {
        Assert-That (-not $Text.Contains($value)) "A private synthetic value reached output."
    }
}

function New-Reply {
    param([string]$Content, [int]$Status = 200, [hashtable]$Headers = @{})
    # PowerShell 7 returns case-insensitive response headers with array values.
    $responseHeaders = [Collections.Generic.Dictionary[string, string[]]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $Headers.Keys) {
        $responseHeaders[$name] = [string[]]@($Headers[$name])
    }
    return [pscustomobject]@{
        Content = $Content
        StatusCode = $Status
        Headers = $responseHeaders
    }
}

function Read-Host {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Prompt, [switch]$AsSecureString)
    $global:TunnelflightTestState.Prompts.Add([pscustomobject]@{
        Prompt = $Prompt
        Secure = [bool]$AsSecureString
    })
    if ($AsSecureString) {
        $password = ConvertTo-SecureString $global:TunnelflightPrivateValues[1] -AsPlainText -Force
        $global:TunnelflightTestState.Passwords.Add($password)
        return $password
    }
    return $global:TunnelflightTestState.Options.Username
}

function Invoke-WebRequest {
    [CmdletBinding()]
    param(
        [uri]$Uri,
        [string]$Method,
        [Collections.IDictionary]$Headers,
        [Microsoft.PowerShell.Commands.WebRequestSession]$WebSession,
        [int]$TimeoutSec,
        [int]$OperationTimeoutSeconds,
        [int]$MaximumRedirection,
        [switch]$UseBasicParsing,
        [string]$Body,
        [string]$ContentType
    )
    $state = $global:TunnelflightTestState
    $path = $Uri.AbsolutePath
    $request = [pscustomobject]@{
        Uri = $Uri
        Method = $Method
        Headers = $Headers.Clone()
        WebSession = $WebSession
        Timeout = $TimeoutSec
        ReadTimeout = $OperationTimeoutSeconds
        MaximumRedirection = $MaximumRedirection
        BasicParsing = [bool]$UseBasicParsing
        Body = $Body
        ContentType = $ContentType
        Parameters = @($PSBoundParameters.Keys)
    }
    $state.Calls.Add($request)
    $allowedReads = @(
        "/api/account/profile/user",
        "/api/account/notifications/requests",
        "/api/public/skills/",
        "/api/account/dashboard/flyer-skills-levels/8249137605"
    )
    if ($Uri.Scheme -ne "https" -or $Uri.Host -ne "api.tunnelflight.com" -or
        -not (($Method -eq "POST" -and $path -eq "/api/auth/login") -or
        ($Method -eq "GET" -and $path -in $allowedReads))) {
        $state.Violations.Add("Unexpected endpoint or method")
        throw "Blocked unexpected request in offline harness"
    }
    if ($TimeoutSec -ne 15 -or $OperationTimeoutSeconds -ne 15 -or
        -not $PSBoundParameters.ContainsKey("MaximumRedirection") -or
        $MaximumRedirection -ne 0 -or -not $UseBasicParsing) {
        $state.Violations.Add("Unsafe request options")
        throw "Blocked unsafe request options in offline harness"
    }
    if ($state.Options.FailurePath -eq $path) {
        switch ($state.Options.FailureKind) {
            "connection" { throw [Net.Http.HttpRequestException]::new($global:TunnelflightPrivateValues[6]) }
            "http" {
                $response = [Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]$state.Options.Status)
                $response.Content = [Net.Http.StringContent]::new($global:TunnelflightPrivateValues[6])
                throw [Microsoft.PowerShell.Commands.HttpResponseException]::new($global:TunnelflightPrivateValues[6], $response)
            }
            "invalid_json" { return New-Reply -Content ("<html>" + $global:TunnelflightPrivateValues[6] + "</html>") }
            "status" { return New-Reply -Content ("{`"private`":`"" + $global:TunnelflightPrivateValues[6] + "`"}") -Status $state.Options.Status }
        }
    }
    if ($path -eq "/api/auth/login") {
        $payload = $Body | ConvertFrom-Json
        if ($payload.username -ne "synthetic.private.account" -or
            $payload.password -ne $global:TunnelflightPrivateValues[1] -or
            $ContentType -ne "application/json") {
            $state.Violations.Add("Incorrect credential payload")
            throw "Blocked invalid login payload in offline harness"
        }
        $token = $global:TunnelflightPrivateValues[2]
        switch ($state.Options.Auth) {
            "token" { return New-Reply -Content (@{ token = $token } | ConvertTo-Json -Compress) }
            "access_token" { return New-Reply -Content (@{ access_token = $token } | ConvertTo-Json -Compress) }
            "nested_token" { return New-Reply -Content (@{ data = @{ token = $token } } | ConvertTo-Json -Compress) }
            "nested_access_token" { return New-Reply -Content (@{ data = @{ access_token = $token } } | ConvertTo-Json -Compress) }
            "header_token" { return New-Reply -Content "{}" -Headers @{ Token = $token } }
            "header_bearer" { return New-Reply -Content "{}" -Headers @{ authorization = "Bearer $token" } }
            "cookie" {
                $WebSession.Cookies.Add($Uri, [Net.Cookie]::new("session", $global:TunnelflightPrivateValues[3], "/"))
                return New-Reply -Content '{"success":true}'
            }
            "none" { return New-Reply -Content '{"success":true}' }
        }
        throw "Unknown synthetic authentication mode"
    }
    $hasToken = [string]$Headers["token"] -eq $global:TunnelflightPrivateValues[2]
    $cookie = $WebSession.Cookies.GetCookies($Uri)["session"]
    $hasCookie = $null -ne $cookie -and $cookie.Value -eq $global:TunnelflightPrivateValues[3]
    if (-not $hasToken -and -not $hasCookie) {
        $response = [Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]::Unauthorized)
        throw [Microsoft.PowerShell.Commands.HttpResponseException]::new($global:TunnelflightPrivateValues[6], $response)
    }
    switch ($path) {
        "/api/account/profile/user" {
            if ($state.Options.MissingIdentity) { return New-Reply -Content "{}" }
            return New-Reply -Content (@{
                member_id = $global:TunnelflightPrivateValues[4]
                private_details = $global:TunnelflightPrivateValues[5]
            } | ConvertTo-Json -Compress)
        }
        "/api/account/notifications/requests" { return New-Reply -Content $state.Options.NotificationJson }
        "/api/public/skills/" { return New-Reply -Content '[{"name":"synthetic-profile-DO-NOT-LOG"},{"name":"synthetic-profile-DO-NOT-LOG"}]' }
        default { return New-Reply -Content '{"level":"synthetic-profile-DO-NOT-LOG"}' }
    }
}

function Invoke-Case {
    param(
        [string]$Name,
        [hashtable]$Options = @{},
        [scriptblock]$Check
    )
    $settings = @{
        Auth = "token"
        Username = "  SYNTHETIC.PRIVATE.ACCOUNT  "
        PromptUsername = $false
        DefaultLogPath = $false
        ExistingLog = $false
        InvalidLogPath = $false
        MissingIdentity = $false
        FailurePath = ""
        FailureKind = ""
        Status = 500
        NotificationJson = '{"private":"synthetic-profile-DO-NOT-LOG"}'
    }
    foreach ($key in $Options.Keys) { $settings[$key] = $Options[$key] }
    $caseRoot = Join-Path $testRoot ([Guid]::NewGuid().ToString("N"))
    $null = New-Item -Path $caseRoot -ItemType Directory
    $logFile = Join-Path $caseRoot "summary.log"
    if ($settings.InvalidLogPath) { $logFile = Join-Path $caseRoot "missing/summary.log" }
    $previousContent = "legacy synthetic-profile-DO-NOT-LOG"
    if ($settings.ExistingLog) { [IO.File]::WriteAllText($logFile, $previousContent) }
    $state = @{
        Options = $settings
        Calls = [Collections.Generic.List[object]]::new()
        Prompts = [Collections.Generic.List[object]]::new()
        Passwords = [Collections.Generic.List[Security.SecureString]]::new()
        Output = [Collections.Generic.List[string]]::new()
        Violations = [Collections.Generic.List[string]]::new()
        UnexpectedError = ""
        Log = ""
        Console = ""
        LogFile = $logFile
    }
    $global:TunnelflightTestState = $state
    $arguments = @{}
    if (-not $settings.PromptUsername) { $arguments.Username = $settings.Username }
    if (-not $settings.DefaultLogPath) { $arguments.LogFile = $logFile }
    Push-Location $caseRoot
    try {
        try {
            & $HelperPath @arguments *>&1 | ForEach-Object { $state.Output.Add($_.ToString()) }
        }
        catch {
            $detail = $_.Exception.Message
            foreach ($value in $global:TunnelflightPrivateValues) { $detail = $detail.Replace($value, "[redacted]") }
            $state.UnexpectedError = "$($_.Exception.GetType().FullName): $detail"
        }
        if ($settings.DefaultLogPath) {
            $files = @(Get-ChildItem -LiteralPath $caseRoot -Filter "tunnelflight_api_summary_*.log")
            Assert-That ($files.Count -eq 1) "Default output did not create one timestamped summary."
            $state.LogFile = $files[0].FullName
        }
        if (Test-Path -LiteralPath $state.LogFile) {
            $state.Log = [IO.File]::ReadAllText($state.LogFile)
        }
        $state.Console = $state.Output -join "`n"
        Assert-That ($state.UnexpectedError -eq "") "Helper raised an unexpected exception in $Name ($($state.UnexpectedError))."
        Assert-That ($state.Violations.Count -eq 0) "Offline request policy was violated in $Name."
        Assert-PrivateValuesAbsent $state.Console
        if ($settings.ExistingLog) {
            Assert-That ($state.Log -ceq $previousContent) "An existing log was modified."
        }
        else {
            Assert-PrivateValuesAbsent $state.Log
        }
        foreach ($password in $state.Passwords) {
            $disposed = $false
            try { $copy = $password.Copy(); $copy.Dispose() } catch { $disposed = $true }
            Assert-That $disposed "The secure password was not disposed."
        }
        & $Check $state
        $script:Passed++
        Write-Host "PASS $Name"
    }
    finally {
        Pop-Location
        $global:TunnelflightTestState = $null
    }
}

function Assert-Success {
    param([hashtable]$State)
    Assert-That ($State.Calls.Count -eq 5) "A successful run must issue one login and four read requests."
    Assert-That ($State.Prompts.Count -eq 1 -and $State.Prompts[0].Secure) "The password was not requested securely."
    Assert-That ($State.Console.Contains("Read-only API checks finished.")) "The helper did not complete."
    $session = $State.Calls[0].WebSession
    foreach ($request in $State.Calls) {
        Assert-That ([object]::ReferenceEquals($session, $request.WebSession)) "The authenticated session was not reused."
        if ($State.Options.Auth -eq "cookie") {
            Assert-That (-not $request.Headers.Contains("token")) "Cookie authentication added an unnecessary token header."
        }
    }
}

try {
    $tokens = $null
    $parseErrors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($HelperPath, [ref]$tokens, [ref]$parseErrors)
    Assert-That ($parseErrors.Count -eq 0) "The helper has PowerShell syntax errors."
    $parameters = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
    Assert-That ("Password" -notin $parameters) "The helper exposes a plaintext password argument."
    foreach ($auth in @("token", "access_token", "nested_token", "nested_access_token", "header_token", "header_bearer", "cookie")) {
        Invoke-Case -Name "authentication: $auth" -Options @{ Auth = $auth } -Check { param($state) Assert-Success $state }
    }
    Invoke-Case -Name "username prompt and normalization" -Options @{ PromptUsername = $true } -Check {
        param($state)
        Assert-That ($state.Prompts.Count -eq 2) "Expected username and password prompts."
        Assert-That (-not $state.Prompts[0].Secure -and $state.Prompts[1].Secure) "Prompt modes were incorrect."
        Assert-That ($state.Calls.Count -eq 5) "Prompted credentials did not complete the read-only checks."
    }
    Invoke-Case -Name "fresh default summary" -Options @{ DefaultLogPath = $true } -Check { param($state) Assert-Success $state }
    Invoke-Case -Name "existing summary refused" -Options @{ ExistingLog = $true } -Check {
        param($state)
        Assert-That ($state.Calls.Count -eq 0 -and $state.Prompts.Count -eq 0) "An existing path did not stop before credentials."
        Assert-That ($state.Console.Contains("Cannot create a new summary file.")) "Existing path refusal was not explained."
    }
    Invoke-Case -Name "invalid output directory" -Options @{ InvalidLogPath = $true } -Check {
        param($state)
        Assert-That ($state.Calls.Count -eq 0 -and $state.Prompts.Count -eq 0) "An invalid output path did not stop before credentials."
    }
    Invoke-Case -Name "blank username" -Options @{ Username = "  "; PromptUsername = $true } -Check {
        param($state)
        Assert-That ($state.Calls.Count -eq 0 -and $state.Prompts.Count -eq 1) "A blank username reached credential submission."
        Assert-That ($state.Log.Contains("No username supplied; checks stopped.")) "Blank input was not explained."
    }
    foreach ($failure in @("connection", "http", "invalid_json", "status")) {
        Invoke-Case -Name "login failure: $failure" -Options @{
            FailurePath = "/api/auth/login"; FailureKind = $failure; Status = 401
        } -Check {
            param($state)
            Assert-That ($state.Calls.Count -eq 1) "Failed login was retried or followed by other requests."
            Assert-That ($state.Log.Contains("Login failed:")) "Login failure was not summarized."
        }
    }
    Invoke-Case -Name "missing account identity" -Options @{ MissingIdentity = $true } -Check {
        param($state)
        Assert-That ($state.Calls.Count -eq 2) "Missing identity did not stop account reads."
        Assert-That ($state.Log.Contains("Account identity could not be confirmed")) "Missing identity was not explained."
    }
    Invoke-Case -Name "unauthenticated login" -Options @{ Auth = "none" } -Check {
        param($state)
        Assert-That ($state.Calls.Count -le 2) "An unauthenticated login reached account checks."
        Assert-That (-not $state.Log.Contains("Read-only API checks finished.")) "Unauthenticated diagnostics reported success."
    }
    foreach ($status in @(302, 403, 429, 500)) {
        Invoke-Case -Name "read failure: HTTP $status" -Options @{
            FailurePath = "/api/account/notifications/requests"; FailureKind = "http"; Status = $status
        } -Check {
            param($state)
            Assert-That ($state.Calls.Count -eq 5) "A failed diagnostic read was retried or blocked independent checks."
            Assert-That ($state.Log.Contains("Notifications failed: HTTP status=$($state.Options.Status)")) "HTTP failure was not summarized safely."
        }
    }
    foreach ($failure in @("connection", "invalid_json")) {
        Invoke-Case -Name "profile failure: $failure" -Options @{
            FailurePath = "/api/account/profile/user"; FailureKind = $failure
        } -Check {
            param($state)
            Assert-That ($state.Calls.Count -eq 2) "A failed profile did not stop account reads."
            Assert-That ($state.Log.Contains("Account identity could not be confirmed")) "Profile failure was not explained."
        }
    }
    foreach ($json in @("[]", "[{}]", "[{},{}]")) {
        Invoke-Case -Name "array shape: $json" -Options @{ NotificationJson = $json } -Check {
            param($state)
            $expected = @($state.Options.NotificationJson | ConvertFrom-Json).Count
            Assert-That ($state.Log.Contains("Notifications completed: HTTP status=200; JSON shape=array; records=$expected.")) "Array shape or record count was lost."
        }
    }
    foreach ($value in @(
        @{ Json = "null"; Shape = "null"; Count = 0 },
        @{ Json = "false"; Shape = "boolean"; Count = 1 },
        @{ Json = "0"; Shape = "number"; Count = 1 },
        @{ Json = '"synthetic-profile-DO-NOT-LOG"'; Shape = "string"; Count = 1 }
    )) {
        Invoke-Case -Name "scalar shape: $($value.Shape)" -Options @{
            NotificationJson = $value.Json; ExpectedShape = $value.Shape; ExpectedCount = $value.Count
        } -Check {
            param($state)
            Assert-That ($state.Log.Contains("Notifications completed: HTTP status=200; JSON shape=$($state.Options.ExpectedShape); records=$($state.Options.ExpectedCount).")) "Scalar shape or record count was lost."
        }
    }
    Write-Host "Passed $script:Passed offline PowerShell checks."
}
finally {
    Remove-Item -LiteralPath $testRoot -Recurse -Force
    Remove-Variable TunnelflightTestState, TunnelflightPrivateValues -Scope Global
}
