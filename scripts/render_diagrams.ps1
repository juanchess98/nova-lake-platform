# Renders the D2 diagrams in docs/diagrams/src with the pinned D2 Docker image (no local install needed).
#   docs/diagrams/platform.svg           current platform (src/platform.d2)
#   docs/diagrams/evolution/<module>.svg platform after each module (src/evolution_<module>.d2)
#   docs/diagrams/evolution.gif          the modules as an animation (needs Pillow: pip install pillow)

# D2 logs to stderr, which Windows PowerShell 5.1 would turn into errors under "Stop". Exit codes are checked instead.
$ErrorActionPreference = "Continue"
Set-Location (Join-Path $PSScriptRoot "..")

$image = if ($env:D2_IMAGE) { $env:D2_IMAGE } else { "terrastruct/d2:v0.10.1" }
$modules = @("m1", "m2", "m3", "m3_5", "m4", "m5", "m6", "m7", "m8", "m9", "m10", "m11", "m12")
$frames = "docs/diagrams/_frames"
$root = (Get-Location).Path

function Invoke-D2 {
    param([string]$Source, [string]$Target)
    & docker run --rm -v "${root}:/home/debian/src" $image --layout elk --theme 0 --pad 40 $Source $Target
    if ($LASTEXITCODE -ne 0) { throw "D2 failed on $Source" }
}

New-Item -ItemType Directory -Force "docs/diagrams/evolution", $frames | Out-Null
Invoke-D2 "docs/diagrams/src/platform.d2" "docs/diagrams/platform.svg"
foreach ($module in $modules) {
    Invoke-D2 "docs/diagrams/src/evolution_$module.d2" "docs/diagrams/evolution/$module.svg"
}

& python -c "import PIL" 2>$null
if ($LASTEXITCODE -eq 0) {
    $pngs = @()
    foreach ($module in $modules) {
        Invoke-D2 "docs/diagrams/src/evolution_$module.d2" "$frames/$module.png"
        $pngs += "$frames/$module.png"
    }
    & python scripts/diagram_animation.py docs/diagrams/evolution.gif @pngs
}
else {
    Write-Warning "Pillow is not installed: skipped docs/diagrams/evolution.gif (pip install pillow)."
}
Remove-Item -Recurse -Force $frames
