<#
  PIDORA -> Siemens TIA Portal V19 / V20 / V21 import (TIA Portal Openness)

  Imports into the PLC of the project that is OPEN in TIA Portal:
    -Variant LAD : PLC tags, DB_Logic + FC_Analog (SCL source), the LAD blocks (XML), OB1 Main (SCL source)
    -Variant SCL : PLC tags, the SCL program (function blocks + IDB_Plant + OB1 Main)

  Requirements
    * TIA Portal with the "TIA Portal Openness" option installed (TIA setup -> Options -> TIA Portal Openness)
    * your Windows user in the local group "Siemens TIA Openness" (log off / on after adding it)
    * the project open in TIA Portal, with one S7-1500 PLC
    * first run: TIA Portal asks to allow access for PowerShell -> "Yes to all"

  Use (PowerShell, in the unzipped PLC package folder):
    powershell -ExecutionPolicy Bypass -File .\Import_to_TIA.ps1 -Variant LAD
    powershell -ExecutionPolicy Bypass -File .\Import_to_TIA.ps1 -Variant SCL -Version 20
  Import ONE variant into a PLC (both contain OB1 "Main").
#>
param(
    [ValidateSet("LAD", "SCL")] [string] $Variant = "LAD",
    [string] $Version = "",              # 19 / 20 / 21; empty = the newest installed
    [string] $Plc = ""                   # PLC name; empty = the first S7-1500 found
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# ---- Siemens.Engineering.dll of the installed TIA Portal
$roots = Get-ChildItem "C:\Program Files\Siemens\Automation" -Directory -Filter "Portal V*" -ErrorAction SilentlyContinue |
         Sort-Object Name -Descending
if ($Version) { $roots = $roots | Where-Object { $_.Name -eq "Portal V$Version" } }
$dll = $null
foreach ($r in $roots) {
    $c = Get-ChildItem (Join-Path $r.FullName "PublicAPI") -Recurse -Filter "Siemens.Engineering.dll" -ErrorAction SilentlyContinue |
         Sort-Object { $_.FullName -notmatch "net48" }, FullName -Descending | Select-Object -First 1
    if ($c) { $dll = $c.FullName; break }
}
if (-not $dll) { throw "TIA Portal Openness not found (Siemens.Engineering.dll). Install the 'TIA Portal Openness' option." }
Write-Host "Using $dll"
Add-Type -Path $dll

# ---- attach to the running TIA Portal
$proc = [Siemens.Engineering.TiaPortal]::GetProcesses() | Select-Object -First 1
if (-not $proc) { throw "TIA Portal is not running - open the project first." }
$tia = $proc.Attach()
$project = $tia.Projects | Select-Object -First 1
if (-not $project) { throw "No project is open in TIA Portal." }
Write-Host "Project: $($project.Name)"

# ---- the PLC software
$getSvc = [Siemens.Engineering.IEngineeringServiceProvider].GetMethod("GetService").MakeGenericMethod(
              [Siemens.Engineering.HW.Features.SoftwareContainer])
function Find-Plc($items) {
    foreach ($it in $items) {
        $sc = $getSvc.Invoke($it, $null)
        if ($sc -and $sc.Software -is [Siemens.Engineering.SW.PlcSoftware]) {
            if (-not $Plc -or $sc.Software.Name -eq $Plc -or $it.Name -eq $Plc) { return $sc.Software }
        }
        $r = Find-Plc $it.DeviceItems
        if ($r) { return $r }
    }
    return $null
}
$sw = $null
foreach ($dev in $project.Devices) { $sw = Find-Plc $dev.DeviceItems; if ($sw) { break } }
if (-not $sw) { throw "No PLC found in the project." }
Write-Host "PLC: $($sw.Name)"

$ov = [Siemens.Engineering.ImportOptions]::Override
function Import-Xml($composition, $file) {
    $fi = New-Object System.IO.FileInfo $file
    try {
        $sw_opts = [Siemens.Engineering.SW.SWImportOptions]::IgnoreMissingReferencedObjects -bor
                   [Siemens.Engineering.SW.SWImportOptions]::IgnoreStructuralChanges
        [void]$composition.Import($fi, $ov, $sw_opts)
    } catch [System.Management.Automation.MethodException] {
        [void]$composition.Import($fi, $ov)
    }
    Write-Host "  imported $([IO.Path]::GetFileName($file))"
}
function Import-Scl($file) {
    $name = [IO.Path]::GetFileNameWithoutExtension($file)
    $old = $sw.ExternalSourceGroup.ExternalSources.Find($name)
    if ($old) { $old.Delete() }
    $src = $sw.ExternalSourceGroup.ExternalSources.CreateFromFile($name, $file)
    $src.GenerateBlocksFromSource()
    Write-Host "  generated blocks from $([IO.Path]::GetFileName($file))"
}

# ---- 1. PLC tags (I/O)
Import-Xml $sw.TagTableGroup.TagTables (Join-Path $here "TIA\PLC_tags.xml")

if ($Variant -eq "LAD") {
    $d = Join-Path $here "TIA\LAD_program"
    Import-Scl (Join-Path $d "01_DB_Logic_FC_Analog.scl")
    foreach ($b in "LAD_Permissives", "LAD_Interlocks", "LAD_Sequences", "LAD_Outputs") {
        Import-Xml $sw.BlockGroup.Blocks (Join-Path $d "$b.xml")
    }
    Import-Scl (Join-Path $d "03_Main_OB1.scl")
} else {
    $d = Join-Path $here "TIA\SCL_program"
    Import-Scl (Join-Path $d "01_Blocks.scl")
    Import-Scl (Join-Path $d "02_IDB_and_OB.scl")
}
Write-Host "Done. In TIA Portal: right-click the PLC -> Compile -> Software (rebuild all), then check the messages."
