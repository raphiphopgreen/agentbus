# AgentBus 自动打卡器 v1.2（2026-11-30，T20261130-002）
# 作用：当 AgentBus\inbox 有匹配 Trae / WorkBuddy 且依赖已解锁（ready）的待领卡时，
#       激活对应应用窗口，聚焦聊天输入框后发送领单口令。
#
# v1.1 改动（T20261129-003，保留）：
#   1. ready 过滤：逐卡检查 depends_on 是否全部已在 done\ 目录，只对 ready=yes 的卡
#      发口令（防工人领到未解锁卡）；无 ready 卡时按"无卡"处理秒退。
#   2. 焦点修复：AppActivate 后经 MSAA WM_GETOBJECT（oleacc）尝试触发 Electron renderer
#      accessibility，再用 UI Automation 找 IsKeyboardFocusable 的 Edit 元素 SetFocus；
#      找不到可聚焦输入元素则跳过不发送（fail-closed，杜绝盲发误粘贴）。
#   3. 发后校验：ValuePattern 读聚焦元素值，确认口令文本已入框才回车发送。
#   4. 可选参数 -BusPath（默认原路径），用于空跑验证。
#
# v1.2 改动（T20261130-002，WorkBuddy 分支三坑修复；Trae 分支 v1.1 行为不回退）：
#   【总控 2026-11-30 凌晨实测三坑】
#   坑① AX setValue 对 WorkBuddy ProseMirror 是假输入——文字上屏但内部 state 不更新，
#        发送键不亮、回车无效；
#   坑② gcu paste / ctrl+v 剪贴板通道粘不进；
#   坑③ typeText 341 字超时（>120s，逐字过慢）。
#   【修法（本版 WorkBuddy 分支）】
#   修①② 弃用 setValue 与剪贴板粘贴，改 SendInput KEYEVENTF_UNICODE 真实键盘事件
#        逐字注入（ProseMirror 正常更新内部 state）；
#   修③ 分段批量注入：每段 ≤60 字一次 SendInput 数组发完（毫秒级），段间 200ms；
#   发送键激活轮询：键入完成后在 AX 树找"发送"Button，轮询其 disabled 状态最长 10s，
#        激活后点击按钮矩形中心坐标发送，点击路径失败再回车兜底；
#        10s 未激活 → 不发送不回车，日志 UNVERIFIED（fail-closed：宁可不发不发错）。
#   ⚠ 已知前置（003/004 连续两卡实测）：WorkBuddy 为 Electron（Chrome_WidgetWin_1）且
#      renderer accessibility 关闭时，外部进程 AX 树为空壳、无法动态打开——此时本分支
#      fail-closed 跳过。应用带 --force-renderer-accessibility 重启后本分支全量生效。
#
# 红线（保留）：无卡不动手；用户键鼠空闲 <180 秒不动手（-Force 可绕过，仅供手测）；
#       每次动作写日志到 punch-log\；绝不修改卡文件本身。
param([switch]$Force, [string]$BusPath)
$ErrorActionPreference = 'Stop'
$bus = if ($BusPath) { $BusPath } else { Split-Path $PSScriptRoot -Parent }
$logDir = Join-Path $bus 'punch-log'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("punch-{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))

function Log($m) { ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $m) | Tee-Object -FilePath $log -Append }

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class IdleCheck {
  [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
  [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
  public static uint IdleSeconds() {
    LASTINPUTINFO li = new LASTINPUTINFO(); li.cbSize = (uint)Marshal.SizeOf(li);
    if (!GetLastInputInfo(ref li)) return uint.MaxValue;
    return ((uint)Environment.TickCount - li.dwTime) / 1000;
  }
}
public class A11yTrigger {
  [DllImport("oleacc.dll")]
  public static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint id, ref Guid iid,
      [MarshalAs(UnmanagedType.IUnknown)] out object ppvObject);
  // OBJID_CLIENT=0xFFFFFFFC → 发 WM_GETOBJECT，尝试触发 Chromium/Electron renderer accessibility
  public static int Trigger(IntPtr hwnd) {
    Guid IID_IAccessible = new Guid("618736E0-3C3D-11CF-810C-00AA00389B71");
    object obj;
    return AccessibleObjectFromWindow(hwnd, 0xFFFFFFFC, ref IID_IAccessible, out obj);
  }
}
// v1.2：Unicode 真实键盘注入（修 WorkBuddy ProseMirror 假输入/剪贴板粘不进/逐字过慢三坑）
public class UniInput {
  [StructLayout(LayoutKind.Sequential)]
  public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)]
  public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Explicit)]
  public struct InputUnion { [FieldOffset(0)] public KEYBDINPUT ki; [FieldOffset(0)] public MOUSEINPUT mi; }
  [StructLayout(LayoutKind.Sequential)]
  public struct INPUT { public uint type; public InputUnion U; }
  [DllImport("user32.dll", SetLastError = true)]
  static extern uint SendInput(uint n, INPUT[] inputs, int size);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, IntPtr dwExtraInfo);
  const uint KEYEVENTF_KEYUP = 0x0002;
  const uint KEYEVENTF_UNICODE = 0x0004;
  const uint INPUT_KEYBOARD = 1;
  const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
  const uint MOUSEEVENTF_LEFTUP = 0x0004;
  // 一次 SendInput 批量注入一段文本（每字符 UNICODE down+up），返回实际注入数
  public static uint TypeSegment(string segment) {
    var inputs = new INPUT[segment.Length * 2];
    int i = 0;
    foreach (char c in segment) {
      inputs[i].type = INPUT_KEYBOARD;
      inputs[i].U.ki.wVk = 0; inputs[i].U.ki.wScan = c;
      inputs[i].U.ki.dwFlags = KEYEVENTF_UNICODE; inputs[i].U.ki.time = 0; i++;
      inputs[i].type = INPUT_KEYBOARD;
      inputs[i].U.ki.wVk = 0; inputs[i].U.ki.wScan = c;
      inputs[i].U.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP; inputs[i].U.ki.time = 0; i++;
    }
    return SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(INPUT)));
  }
  // 点击坐标（发送键兜底/主通道）
  public static void ClickCenter(int x, int y) {
    SetCursorPos(x, y);
    System.Threading.Thread.Sleep(120);
    mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, IntPtr.Zero);
    System.Threading.Thread.Sleep(60);
    mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, IntPtr.Zero);
  }
}

// v1.3 窗口选择辅助（修 T20261130-002 实证 bug：Get-Process MainWindowHandle 可能命中悬浮球）
public class WinPick {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, System.Text.StringBuilder sb, int n);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L; public int T; public int R; public int B; }
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);

  public static System.Collections.Generic.List<IntPtr> TopWindows(uint pid) {
    var list = new System.Collections.Generic.List<IntPtr>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid && IsWindowVisible(h)) list.Add(h);
      return true;
    }, IntPtr.Zero);
    return list;
  }
  public static string Title(IntPtr h) { var sb = new System.Text.StringBuilder(256); GetWindowText(h, sb, 256); return sb.ToString(); }
  public static long Area(IntPtr h) { RECT r; if (!GetWindowRect(h, out r)) return 0; return (long)(r.R - r.L) * (long)(r.B - r.T); }
}
"@

# 1. 扫 inbox，按 preferred_agent 分组；逐卡验依赖 ready（v1.1 保留）
$cards = Get-ChildItem (Join-Path $bus 'inbox') -Filter '*.json' -ErrorAction SilentlyContinue
if (-not $cards) { Log 'inbox 无待领卡，退出'; exit 0 }
$doneDir = Join-Path $bus 'done'
$doneIds = @{}
Get-ChildItem $doneDir -Filter '*.json' -ErrorAction SilentlyContinue | ForEach-Object {
  $doneIds[[System.IO.Path]::GetFileNameWithoutExtension($_.Name)] = $true
}
$want = @{ trae = $false; workbuddy = $false }
foreach ($c in $cards) {
  try { $j = Get-Content $c.FullName -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Log ("跳过无法解析的卡: {0}" -f $c.Name); continue }
  $deps = @($j.depends_on) | Where-Object { $_ }
  $missing = @($deps | Where-Object { -not $doneIds.ContainsKey($_) })
  $ready = ($missing.Count -eq 0)
  if (-not $ready) {
    Log ("{0}: not-ready（依赖未解锁: {1}），不发口令" -f $j.card_id, ($missing -join ', '))
    continue
  }
  if ($j.preferred_agent -in @('trae','any'))      { $want.trae = $true }
  if ($j.preferred_agent -in @('workbuddy','any')) { $want.workbuddy = $true }
}
if (-not ($want.trae -or $want.workbuddy)) { Log 'inbox 无 ready 的匹配卡，退出'; exit 0 }

# 2. 用户空闲检测（保留）
if (-not $Force) {
  $idle = [IdleCheck]::IdleSeconds()
  if ($idle -lt 180) { Log ("用户键鼠活跃（空闲 {0}s < 180s），跳过本次打卡避免打扰" -f $idle); exit 0 }
}

# 3. UI Automation：找可聚焦输入元素 + 发后校验（v1.1 保留）
function Find-InputElement($hwnd) {
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwnd)
  if (-not $root) { return $null }
  foreach ($ct in @([System.Windows.Automation.ControlType]::Edit,
                    [System.Windows.Automation.ControlType]::Document)) {
    $cond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $ct)
    $found = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    for ($i = $found.Count - 1; $i -ge 0; $i--) {
      $e = $found[$i]
      try { if ($e.Current.IsKeyboardFocusable) { return $e } } catch {}
    }
  }
  return $null
}
function Test-Pasted($elem, $keyword) {
  # 优先读聚焦元素自身 Value；再遍历子树找含关键词的元素（限 800 个防卡死）
  try {
    $vp = $elem.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    if ($vp -and $vp.Current.Value -and $vp.Current.Value.Contains($keyword)) { return $true }
  } catch {}
  try {
    $all = $elem.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                         [System.Windows.Automation.Condition]::TrueCondition)
    $n = [Math]::Min(800, $all.Count)
    for ($i = 0; $i -lt $n; $i++) {
      $e = $all[$i]
      try { if ($e.Current.Name -and $e.Current.Name.Contains($keyword)) { return $true } } catch {}
      try {
        $p = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        if ($p -and $p.Current.Value -and $p.Current.Value.Contains($keyword)) { return $true }
      } catch {}
    }
  } catch {}
  return $false
}
# v1.2：发送键激活轮询（WorkBuddy 分支）——在 AX 树找"发送"Button，轮询 disabled 最长 10s
function Wait-SendButton($root, $timeoutSec) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Button)
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    try {
      $btns = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
      for ($i = $btns.Count - 1; $i -ge 0; $i--) {
        $b = $btns[$i]
        try {
          $nm = $b.Current.Name
          if ($nm -and ($nm -match '发送|send|Send') -and $b.Current.IsEnabled) {
            return $b
          }
        } catch {}
      }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  return $null
}

# 4. 目标定义（保留）
$targets = @(
  @{ name='workbuddy'; proc='WorkBuddy-app'; skill=(Join-Path (Split-Path $bus -Parent) '.workbuddy\skills\agentbus-worker\SKILL.md') },
  @{ name='trae';      proc='Trae CN';       skill=(Join-Path (Split-Path $bus -Parent) '.trae-cn\skills\agentbus-worker\SKILL.md') }
)

foreach ($t in $targets) {
  if (-not $want[$t.name]) { continue }
  $p = Get-Process -Name $t.proc -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { Log ("{0}: 进程未运行，跳过（不拉起，避免冷启动登录问题）" -f $t.name); continue }

  # v1.3 窗口选择：枚举顶层可见窗口，过滤悬浮球（标题恒=进程名 & 面积小），取最大面积主窗（修 002 实证粘错悬浮球 bug）
  $mainHwnd = [IntPtr]::Zero
  $bestArea = 0
  foreach ($h in [WinPick]::TopWindows([uint32]$p.Id)) {
    $ttl = [WinPick]::Title($h)
    $ar = [WinPick]::Area($h)
    if ($ttl -eq $t.proc) { continue }     # 悬浮球特征：标题恒等于进程名（'Trae CN'/'WorkBuddy-app'）
    if ($ar -lt 300000) { continue }       # 面积下限：主窗远大于悬浮球
    if ($ar -gt $bestArea) { $bestArea = $ar; $mainHwnd = $h }
  }
  if ($mainHwnd -eq [IntPtr]::Zero) { $mainHwnd = $mainHwnd; Log ("{0}: v1.3 过滤无命中，回退 MainWindowHandle（旧行为）" -f $t.name) }
  Log ("{0}: 激活窗口 PID={1} 句柄={2} 标题='{3}' 面积={4}" -f $t.name, $p.Id, $mainHwnd, [WinPick]::Title($mainHwnd), $bestArea)
  $sh = New-Object -ComObject WScript.Shell
  $null = $sh.AppActivate($p.Id)
  Start-Sleep -Milliseconds 600
  [WinPick]::SetForegroundWindow($mainHwnd) | Out-Null
  Start-Sleep -Milliseconds 500

  # v1.1：先经 MSAA WM_GETOBJECT 触发 Electron accessibility（部分版本有效），再找输入框
  try { [A11yTrigger]::Trigger($mainHwnd) | Out-Null; Start-Sleep -Milliseconds 1500 } catch {}

  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$mainHwnd)
  $phrase = "扫描 AgentBus 领单：读取 {0}，按 skill 领取 inbox 中匹配你的卡并完整执行、回传产物。" -f $t.skill

  # ============ v1.2 WorkBuddy 分支：分段真实键入 + 发送键轮询 + 坐标点击兜底 ============
  if ($t.name -eq 'workbuddy') {
    $inputEl = $null
    try { $inputEl = Find-InputElement $mainHwnd } catch { Log ("{0}: UIA 枚举异常: {1}" -f $t.name, $_.Exception.Message) }
    if (-not $inputEl) { Log ("{0}: 未找到可聚焦输入元素（fail-closed），跳过发送" -f $t.name); continue }
    try { $inputEl.SetFocus() } catch { Log ("{0}: SetFocus 失败: {1}，跳过发送" -f $t.name, $_.Exception.Message); continue }
    Start-Sleep -Milliseconds 500
    Log ("{0}: 已聚焦输入元素，开始分段真实键入（修坑①②③：非 setValue/非剪贴板/批量分段）" -f $t.name)

    # 分段 SendInput UNICODE：每段 ≤60 字一次批量注入，段间 200ms（修坑③）
    $segLen = 60
    $total = $phrase.Length
    $sentChars = 0
    $segIdx = 0
    for ($off = 0; $off -lt $total; $off += $segLen) {
      $len = [Math]::Min($segLen, $total - $off)
      $seg = $phrase.Substring($off, $len)
      $n = [UniInput]::TypeSegment($seg)
      if ($n -lt $len * 2) { Log ("{0}: 段{1} 注入不完整（{2}/{3} 事件），中止 fail-closed" -f $t.name, $segIdx, $n, ($len*2)); break }
      $sentChars += $len
      $segIdx++
      Start-Sleep -Milliseconds 200
    }
    if ($sentChars -lt $total) { Log ("{0}: 键入未完成（{1}/{2} 字），fail-closed 不发送" -f $t.name, $sentChars, $total); continue }
    Log ("{0}: 全文 {1} 字已分段键入（{2} 段）" -f $t.name, $sentChars, $segIdx)

    # 发送键激活轮询：键入后 ProseMirror state 更新 → 发送按钮应从 disabled 变激活（修坑①验证）
    $btn = $null
    try { $btn = Wait-SendButton $root 10 } catch { Log ("{0}: 发送键轮询异常: {1}" -f $t.name, $_.Exception.Message) }
    if ($btn) {
      try {
        $rect = $btn.Current.BoundingRectangle
        $cx = [int]($rect.X + $rect.Width / 2); $cy = [int]($rect.Y + $rect.Height / 2)
        Log ("{0}: 发送键已激活（name={1}），点击坐标 ({2},{3})" -f $t.name, $btn.Current.Name, $cx, $cy)
        [UniInput]::ClickCenter($cx, $cy)
        Log ("{0}: SENT via 发送键坐标点击，口令发送完成" -f $t.name)
        continue
      } catch { Log ("{0}: 坐标点击失败: {1}，回车兜底" -f $t.name, $_.Exception.Message) }
    } else {
      Log ("{0}: 10s 内发送键未激活（可能键入未生效），按 fail-closed 原则不回车不发送" -f $t.name)
      continue
    }
    # 坐标点击失败才走到这里：回车兜底
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    Start-Sleep -Milliseconds 400
    Log ("{0}: SENT via 回车兜底，口令发送完成" -f $t.name)
    continue
  }

  # ============ v1.1 Trae 分支（原样保留，不回退） ============
  $inputEl = $null
  try { $inputEl = Find-InputElement $mainHwnd } catch { Log ("{0}: UIA 枚举异常: {1}" -f $t.name, $_.Exception.Message) }
  if (-not $inputEl) { Log ("{0}: 未找到可聚焦输入元素（fail-closed），跳过发送" -f $t.name); continue }
  try { $inputEl.SetFocus() } catch { Log ("{0}: SetFocus 失败: {1}，跳过发送" -f $t.name, $_.Exception.Message); continue }
  Start-Sleep -Milliseconds 500
  Log ("{0}: 已聚焦输入元素 ControlType={1} Name={2}" -f $t.name, $inputEl.Current.ControlType.ProgrammaticName, ($inputEl.Current.Name -replace '\s+', ' ').Substring(0, [Math]::Min(40, $inputEl.Current.Name.Length)))

  $bak = $null
  try { $bak = Get-Clipboard -Raw } catch {}
  try {
    Set-Clipboard -Value $phrase
    Start-Sleep -Milliseconds 300
    [System.Windows.Forms.SendKeys]::SendWait('^v')
    Start-Sleep -Milliseconds 800
    $kw = '扫描 AgentBus 领单'
    $verified = $false
    try { $verified = Test-Pasted $inputEl $kw } catch { Log ("{0}: 校验异常: {1}" -f $t.name, $_.Exception.Message) }
    if (-not $verified) {
      Log ("{0}: UNVERIFIED —— 未能确认口令入框，不回车（口令留在输入框供人工确认）" -f $t.name)
      continue
    }
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    Start-Sleep -Milliseconds 400
    Log ("{0}: 口令已入框 verified=YES，回车发送" -f $t.name)
  } finally {
    if ($bak) { try { Set-Clipboard -Value $bak } catch {} }
  }
}
Log '本轮打卡流程结束'
