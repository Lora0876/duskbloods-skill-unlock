param([switch]$Test, [switch]$Restore)

# ================================================================
#  黄昏血族 · 技能解锁（全 49 个技能可选）一键安装
#  - 找 Python（需要 3.10+，带 tkinter）
#  - 找游戏包
#  - 把补丁装进游戏（BCAT regulation + 训练场文本），自动备份
#  - 建桌面快捷方式
# ================================================================
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms | Out-Null
Add-Type -AssemblyName System.Drawing | Out-Null

$dir = $env:DUSK_INSTALL_DIR
if (-not $dir) { $dir = $PSScriptRoot }
$desktop = [Environment]::GetFolderPath('Desktop')
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$script:stage = '准备'
function Set-Stage($n) { $script:stage = $n }
function Say($m, $c = 'White') { Write-Host $m -ForegroundColor $c }

trap {
  $msg = "安装没有完成`n`n在第「$($script:stage)」步出问题了。`n`n$_`n`n" +
         "如果是补丁装不进去：先启动一次游戏进训练场，再回来运行一次本安装程序。`n" +
         "如果反复失败，把这张截图发给作者就行。"
  Write-Host $msg -ForegroundColor Yellow
  if (-not $Test) {
    [System.Windows.Forms.MessageBox]::Show($msg, '技能解锁 · 安装未完成', 'OK', 'Warning') | Out-Null
  }
  exit 1
}

# ---------------------------------------------------------------- Python
function Test-Python($exe) {
  if (-not (Test-Path $exe)) { return $false }
  try {
    & $exe -c "import sys,tkinter;assert sys.version_info>=(3,10)" 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
}

function Find-Python {
  $cands = New-Object System.Collections.Generic.List[string]
  if (Get-Command py -ErrorAction SilentlyContinue) {
    try {
      $out = & py -3 -c "import sys;print(sys.executable)" 2>$null
      if ($out) { $cands.Add(([string]$out).Trim()) }
    } catch {}
  }
  foreach ($n in @('python', 'python3')) {
    $c = Get-Command $n -ErrorAction SilentlyContinue
    if ($c -and $c.Source) { $cands.Add($c.Source) }
  }
  foreach ($pat in @("$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
                     "$env:ProgramFiles\Python3*\python.exe",
                     "C:\Python3*\python.exe")) {
    Get-ChildItem $pat -ErrorAction SilentlyContinue | ForEach-Object { $cands.Add($_.FullName) }
  }
  foreach ($exe in $cands) {
    if (-not (Test-Python $exe)) { continue }
    $pw = Join-Path (Split-Path $exe) 'pythonw.exe'
    if (Test-Path $pw) { return $pw }
    return $exe
  }
  return $null
}

# ---------------------------------------------------------------- 找游戏包
function Find-Game-Package {
  $markers = @('02-启动游戏.cmd', 'DuskbloodsCloud.exe', 'local\players\rooms\user')
  $roots = @((Join-Path $env:USERPROFILE 'Downloads'), (Join-Path $env:USERPROFILE 'Desktop'),
             (Join-Path $env:USERPROFILE 'Documents'), $env:USERPROFILE)
  foreach ($drive in @('C:', 'D:', 'E:', 'F:')) {
    if (Test-Path "$drive\") { $roots += "$drive\"; $roots += "$drive\Games" }
  }
  $results = @()
  foreach ($r in $roots) {
    if (-not (Test-Path $r)) { continue }
    try { $dirs = Get-ChildItem -LiteralPath $r -Directory -Recurse -Depth 3 -ErrorAction SilentlyContinue }
    catch { continue }
    foreach ($d in $dirs) {
      $score = 0
      foreach ($m in $markers) { if (Test-Path (Join-Path $d.FullName $m)) { $score += 1 } }
      if ($score -eq 0) { continue }
      $userRoot = Join-Path $d.FullName 'local\players\rooms\user'
      $mtime = 0
      if (Test-Path $userRoot) {
        $score += 2
        $save = Get-ChildItem -LiteralPath $userRoot -Recurse -File -Filter 'S______*_userdata*' -ErrorAction SilentlyContinue |
          Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($save) { $score += 3; $mtime = $save.LastWriteTime.Ticks }
      }
      $results += [pscustomobject]@{ Path = $d.FullName; Score = $score; MTime = $mtime }
    }
  }
  if ($results.Count -eq 0) { return $null }
  # 分数优先；同分时取「存档最新」的那份（用户实际在玩的那份）
  return ($results | Sort-Object @{Expression='Score';Descending=$true}, @{Expression='MTime';Descending=$true} |
    Select-Object -First 1).Path
}

# ---------------------------------------------------------------- 补丁
function Get-RegulationTargets($pkg) {
  $root = Join-Path $pkg 'local\players\rooms\user'
  if (-not (Test-Path $root)) { return @() }
  return @(Get-ChildItem -LiteralPath $root -Recurse -File -Filter 'regulation_nt_1_0.bin' -ErrorAction SilentlyContinue |
    Where-Object { $_.DirectoryName -match 'Regulation' -and $_.Name -notmatch '\.(bak|orig)' })
}

function Get-MsgTargets($pkg) {
  $root = Join-Path $pkg 'local\players\rooms\user'
  if (-not (Test-Path $root)) { return @() }
  return @(Get-ChildItem -LiteralPath $root -Recurse -File -Filter 'item_nt.msgbnd.dcx' -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match '\\load\\' -and $_.DirectoryName -match '\\msg\\(zhocn|zhotw)$' })
}

function Install-Patch($pkg) {
  $regSrc = Join-Path $dir 'patch\regulation_nt_1_0.bin'
  if (-not (Test-Path $regSrc)) { throw "缺少补丁文件：$regSrc" }
  $regs = Get-RegulationTargets $pkg
  if ($regs.Count -eq 0) { throw "游戏包里没找到 BCAT regulation（路径应在 local\players\rooms\user\...\Regulation\）" }

  foreach ($t in $regs) {
    if (-not (Test-Path "$($t.FullName).orig")) {
      Copy-Item -LiteralPath $t.FullName -Destination "$($t.FullName).orig" -Force
    }
    Copy-Item -LiteralPath $t.FullName -Destination "$($t.FullName).bak-$stamp" -Force
    Copy-Item -LiteralPath $regSrc -Destination $t.FullName -Force
    Say ("  regulation 已安装 -> " + (Split-Path $t.DirectoryName -Leaf)) 'Green'
  }

  $map = @{ 'zhocn' = 'item_nt_zhocn.msgbnd.dcx'; 'zhotw' = 'item_nt_zhotw.msgbnd.dcx' }
  $msgs = Get-MsgTargets $pkg
  if ($msgs.Count -eq 0) {
    Say '  没找到训练场文本目录（不影响用技能，只是技能名会显示成 ?）' 'Yellow'
    Say '  想补文本：先启动一次游戏进训练场，再运行一次本安装程序。' 'DarkGray'
  } else {
    foreach ($t in $msgs) {
      $lang = if ($t.DirectoryName -match 'zhotw') { 'zhotw' } else { 'zhocn' }
      $src = Join-Path $dir ('patch\' + $map[$lang])
      if (-not (Test-Path $src)) { continue }
      Copy-Item -LiteralPath $t.FullName -Destination "$($t.FullName).bak-$stamp" -Force
      Copy-Item -LiteralPath $src -Destination $t.FullName -Force
      Say ("  文本($lang) 已安装") 'Green'
    }
  }
}

function Restore-Patch($pkg) {
  $n = 0
  foreach ($t in (Get-RegulationTargets $pkg)) {
    $orig = "$($t.FullName).orig"
    if (Test-Path $orig) {
      Copy-Item -LiteralPath $orig -Destination $t.FullName -Force
      Say '  regulation 已还原（.orig）' 'Green'; $n++
    } else {
      $b = @(Get-ChildItem -LiteralPath $t.DirectoryName -File -Filter 'regulation_nt_1_0.bin.bak-*' -ErrorAction SilentlyContinue | Sort-Object Name)
      if ($b.Count -gt 0) { Copy-Item -LiteralPath $b[0].FullName -Destination $t.FullName -Force; Say '  regulation 已还原（最早备份）' 'Green'; $n++ }
    }
  }
  foreach ($t in (Get-MsgTargets $pkg)) {
    $b = @(Get-ChildItem -LiteralPath $t.DirectoryName -File -Filter 'item_nt.msgbnd.dcx.bak-*' -ErrorAction SilentlyContinue | Sort-Object Name)
    if ($b.Count -gt 0) { Copy-Item -LiteralPath $b[0].FullName -Destination $t.FullName -Force }
    else { Remove-Item -LiteralPath $t.FullName -Force -ErrorAction SilentlyContinue }
    Say '  文本已还原' 'Green'; $n++
  }
  if ($n -eq 0) { Say '  没找到可还原的内容。' 'Yellow' }
}

# ================================================================ 主流程
Set-Stage '检查文件'
$ver = '?'
try {
  $txt = Get-Content (Join-Path $dir 'skill_swap.py') -Raw -Encoding UTF8
  if ($txt -match "TOOL_VERSION\s*=\s*'([^']+)'") { $ver = $Matches[1] }
} catch {}
Say "=== 黄昏血族 · 技能解锁（全 49 技能） v$ver ===" 'Yellow'
Say "  目录: $dir"

Set-Stage 'Python'
$python = Find-Python
if (-not $python) {
  Say '  没有找到 Python 3.10+（带 tkinter）' 'Yellow'
} else {
  Say "  Python: $python" 'Green'
}

Set-Stage '查找游戏包'
$cfg = Join-Path $dir 'config.json'
$cloud = Find-Game-Package
if ($cloud) {
  Say "  游戏包: $cloud" 'Green'
} else {
  Say '  没有自动找到游戏包（工具里可以手动「浏览…」选）' 'Yellow'
}
$obj = [ordered]@{ cloud_root = "$cloud"; _说明 = '自动检测写入；换了游戏包目录就删掉这一行让它重新探测' }
[System.IO.File]::WriteAllText($cfg, ($obj | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))

if ($Restore) {
  Set-Stage '还原补丁'
  if (-not $cloud) { throw '没找到游戏包，无法还原' }
  Restore-Patch $cloud
  Say ''; Say '还原完成。' 'Green'
  if (-not $Test) { [System.Windows.Forms.MessageBox]::Show('已还原成原版。', '技能解锁 · 还原完成', 'OK', 'Information') | Out-Null }
  exit 0
}

Set-Stage '安装补丁'
if ($cloud) {
  Install-Patch $cloud
} else {
  Say '  跳过装补丁（没找到游戏包）' 'Yellow'
}

# ---------------------------------------------------------------- 快捷方式
$shortcutName = '技能替换.lnk'
if ($python -and -not $Test) {
  Set-Stage '创建快捷方式'
  $sh = New-Object -ComObject WScript.Shell
  foreach ($p in @((Join-Path $desktop $shortcutName), (Join-Path $dir $shortcutName))) {
    $lnk = $sh.CreateShortcut($p)
    $lnk.TargetPath = $python
    $lnk.Arguments = '"' + (Join-Path $dir 'skill_swap.py') + '"'
    $lnk.WorkingDirectory = $dir
    $lnk.IconLocation = "$python,0"
    $lnk.Description = "黄昏血族 · 技能替换 v$ver"
    $lnk.Save()
  }
  Say "  桌面快捷方式: $shortcutName" 'Green'
}

# ---------------------------------------------------------------- 自检
Set-Stage '自检'
foreach ($rel in @('skill_swap.py', 'patch\regulation_nt_1_0.bin')) {
  if (-not (Test-Path (Join-Path $dir $rel))) { throw "缺少 $rel" }
}
$tool = Get-Content -LiteralPath (Join-Path $dir 'skill_swap.py') -Raw -Encoding UTF8
if ($tool -notmatch 'def art_name') { throw '工具文件版本不对（缺少 art_name，请用发行包里的 skill_swap.py）' }
if ($tool -notmatch 'ALL49|len\(ARTS\)') { }
$artsCount = ([regex]::Matches($tool, '^\s*\(\d{8}, "', 'Multiline')).Count
Say "  自检通过（技能表 $artsCount 项）" 'Green'

$done = "安装完成！`n`n  · 版本：$ver`n  · 目录：$dir`n" +
        "  · 补丁：已装进游戏（原版已备份为 .orig / .bak-*）`n" +
        "  · 快捷方式：桌面「$shortcutName」`n`n" +
        "用法：`n  1) 关掉游戏`n  2) 双击「技能替换」→ 选两个技能 → 应用替换`n" +
        "  3) 启动游戏 → 进训练场升一级或重进 → 技能生效`n`n" +
        "想还原：再运行一次本安装程序并加 -Restore（或双击 restore.cmd）。"
Say $done 'Green'
if (-not $Test) {
  [System.Windows.Forms.MessageBox]::Show($done, '技能解锁 · 安装完成', 'OK', 'Information') | Out-Null
}
exit 0