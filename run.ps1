param()

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = "python"

$resumePath = Read-Host "Resume PDF path (leave blank to auto-discover)"
$githubUsername = Read-Host "GitHub username"
$repoNamesRaw = Read-Host "Specific repo names, comma-separated (optional)"
$targetRole = Read-Host "Target role"
$targetCompany = Read-Host "Target company (optional)"
$outputFormat = Read-Host "Output format: json or markdown [markdown]"
if (-not $outputFormat) { $outputFormat = "markdown" }

$argsList = @(
  (Join-Path $repoRoot "src\index.py"),
  "--github-username", $githubUsername,
  "--target-role", $targetRole,
  "--output-format", $outputFormat
)

if ($resumePath) {
  $argsList += @("--resume-path", $resumePath)
}
if ($targetCompany) {
  $argsList += @("--target-company", $targetCompany)
}
if ($repoNamesRaw) {
  $repoNamesRaw.Split(",") | ForEach-Object {
    $name = $_.Trim()
    if ($name) {
      $argsList += @("--repo-name", $name)
    }
  }
}

& $python @argsList
