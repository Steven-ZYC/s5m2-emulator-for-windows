# Windows 移植与修复记录

本文记录把 Panasonic LUMIX DC-S5M2 V3.7 固件的 QEMU 模拟器从 macOS 搬到 Windows（纯 CMD，不用 WSL/Linux）这一轮做了什么、为什么这样做、实测结果如何，以及还剩哪些问题。日常使用看 [README-Windows.md](../README-Windows.md)，模型内部原理看 [development-notes.md](development-notes.md)。

## 1. 结果一览

| 项目 | 状态 |
| --- | --- |
| Windows 入口 `setup.cmd` / `build.cmd` / `run.cmd` / `run.py` | 完成，QEMU 9.2.4 + `s5m2` 机器在 MSYS2 UCRT64 下构建通过 |
| 黑屏（内核 GIC 重分配器 panic） | 完成，见 §3.1 |
| 画面闪烁 / 残影 / 撕裂 | 完成，见 §3.2 |
| Windows 150% DPI 下画面锯齿 | 完成，SDL 线性缩放，见 §3.3 |
| 软件校验占住 BQL 导致整机变慢 | 完成，换 SSE4.2 硬件 CRC，见 §3.4 |
| 网页遥控器（代替鼠标操作） | 完成，见 §3.5 |
| 卡帧 / 速度 | 已定位为 TCG 固有开销，绑核与重编均无可见提升，见 §4 |
| 两实例共存、headless 基准 | 未解决，见 §6 |

## 2. 环境要求

- Windows 10/11，Python 3.9+（`py -3`），Git for Windows 自带的东西不需要。
- [MSYS2](https://www.msys2.org/) 装在 `C:\msys64`（或设置 `MSYS2_ROOT`），UCRT64 环境，包列表见 `emulator\setup.cmd`。
- 内存：模拟器一次申请 4.5 GB（客机 4041 MiB + 高区 512 MiB），主机可用内存要留够，否则启动时直接退出，见 §6.3。
- 显卡无关：显示链路是软件扫出 + SDL 纹理，GPU 占用接近 0。

```
emulator\setup.cmd        安装 MSYS2 包（已装可跳过）
emulator\build.cmd        下载目录已有源码，配置 + ninja，产出 work\qemu-s5m2\build\qemu-system-aarch64.exe
emulator\run.cmd --camera-ui
emulator\web-remote.cmd   网页遥控器，模拟器没开会自动启动它
```

## 3. 做过的事

### 3.1 黑屏：GICR TYPER 亲和值错误

现象：窗口全黑，串口日志停在内核启动早期。根因是 `s5m2_create_gic` 里重分配器（GICR）的 TYPER 寄存器亲和值不符合 Linux 4.19 的期望，内核直接 panic。已在 `s5m2_create_gic` 中重写 TYPER 生成逻辑，串口能走到 `Run /sbin/init`，RTOS 起来后 LCD 有画面。

未查清的一点：realize 阶段读到 CPU0 的 `mp-affinity` 为 0 的根因没有深究，目前是绕过。

### 3.2 闪烁 / 残影 / 撕裂：合成后再上屏

原来每个刷新周期（约 33 Hz）直接从 RTOS 的 OSD 缓冲扫出，RTOS 原地重绘时会把半成品画面送出去。现在：

- 纯 OSD 帧先合成到私有缓冲 `fb->frame`；
- 对 OSD 区域（`ram + address + SOURCE_Y*stride`，`height*stride` 字节）在合成前后各算一次 CRC32C，不一致就丢帧；
- 新画面必须在相邻两次刷新间保持不变才上屏；连续 3 帧都在变则强制上屏，避免永远不出图；
- 有取景画面（picture）时直通每帧上屏。

`S5M2Fb` 新增 `shown_crc / previous_crc / unstable_frames / frame`，`s5m2_fb_gfx_update` 仅在 scanout 返回 true 时调用 `dpy_gfx_update_full`。

### 3.3 DPI 缩放锯齿：SDL 纹理滤镜

Windows 150% DPI 把 800×600 的窗口拉到 1200×800，SDL 默认最近邻采样，字体全是毛边。`emulator\tools\patch-qemu-source.py` 的 `patch_sdl_scale()` 在 `ui/sdl2-2d.c` 的 `SDL_CreateTexture` 之后按环境变量 `S5M2_SDL_SCALE`（`nearest` / `linear` / `best`，默认 `linear`）调用 `SDL_SetTextureScaleMode`；`run.py` 对应新增 `--scale-filter`。补丁是幂等的，重复 build 不会叠加。

### 3.4 "整机变慢"：CRC 别用查表实现

§3.2 的 CRC 最初用 QEMU 自带的 `crc32c()`（查表，约 300 MB/s）。每帧要对 3 MB 算两次，约 20 ms 且持有 BQL，期间所有 vCPU 停摆，整机速度掉到四成——这就是用户感觉"好卡"的第一个根因（gdb 采样主线程 40/40 次都在 `crc32c`）。

`s5m2.c` 新增 `s5m2_crc32c_sse42`（`__attribute__((target("sse4.2")))` + `_mm_crc32_u64/u32/u8`），运行时 `__builtin_cpu_supports("sse4.2")` 检测，不支持则退回 `crc32c`。修后按键到画面变化（菜单页）120～190 ms，空闲 CPU 约 0.32 核。

### 3.5 网页遥控器

SDL 窗口要鼠标点、键盘要焦点，用起来别扭，所以做了一个网页遥控器：

- `emulator\web-remote.py`：Python 标准库 `ThreadingHTTPServer`，内嵌 HTML，端口 8765；`web-remote.cmd` 是入口。
- 页面：方向拨盘（短按一格，长按 350 ms 变持续按住）、MENU/SET、RETURN、QUICK、回放、连发 5 格、半按/全按快门（按住）、模式拨盘 录像/P/A/S/M、驱动 1/2；也认键盘。`--lan` 让手机控制。
- 原理：`run.cmd` 默认带 `-qmp tcp:127.0.0.1:4444`，服务端把按钮名映射成 QMP qcode（`up/down/left/right`、`menu→ret`、`quick→tab`、`return→esc`、`playback→backspace`、`half→spc`、`full→f`、`video→v`、`p/a/s/m`、`1/2`），通过 `input-send-event` 发给 QEMU，模型里 `s5m2_camera_keys` / `s5m2_mode_dial` 再映射成相机按键。
- 接口：`/api/tap {qcode,ms}`、`/api/down`、`/api/up`、`/api/status`。
- 注意 QMP 事件格式必须是 `{"execute":"input-send-event","arguments":{"events":[{"type":"key","data":{"down":true,"key":{"type":"qcode","data":"ret"}}}]}}`；写成 `"type":"qcode"` 或者漏掉 `arguments` 都会返回 error 而不是报错，按键不会发出去。

### 3.6 启动调度选项

`run.py` 新增 `--affinity pcores|all|0xMASK` 和 `--priority normal|above|high`（环境变量 `S5M2_AFFINITY` / `S5M2_PRIORITY`），启动 QEMU 后用 `GetSystemCpuSetInformation` 取效率等级最高的核（Intel 大小核 CPU 上就是 P 核），`SetProcessAffinityMask` + `SetPriorityClass`。默认 `pcores + above`。实测见 §4：没有可见提升，保留只是给用户一个可调的开关。

## 4. 速度：实测与结论

测法：对运行中的实例通过 QMP 发按键，`PrintWindow` 每 40 ms 抓一次窗口，记录按键到"第一个像素变化"的时间，每个键前等几秒让上一帧画完。

| 配置 | 页面 | 按键 → 画面开始变化 |
| --- | --- | --- |
| 修复 CRC 后 | 菜单页 | 0.12～0.19 s（整页切换首次约 1.4 s） |
| 默认调度 | 时钟设置页 | 0.85～1.0 s |
| 绑 P 核 + 高于正常 | 时钟设置页 | 0.94～1.1 s |
| `-O3 -march=native` 重编 QEMU | 时钟设置页 | 0.85～1.0 s |

结论：

1. **不是显卡问题**，GPU 计数器里模拟器进程不到 1%。
2. 响应时间取决于页面：菜单页约 0.15 s，时钟设置页（大号字体逐位重画）约 1 s。瓶颈是固件自己——RTOS 每按一次键要靠 TCG 逐条翻译 ARM 指令重画一屏。对主线程和 4 个 vCPU 线程采样，时间全部在纯指令翻译里，没有任何模型回调是热点。
3. 主机侧能做的（绑核、提优先级、`-O3 -march=native`）都在误差范围内。`-O3` 版留在 `C:\s5m2-work\qemu-s5m2\build\qemu-system-aarch64-o3.exe`（构建目录，不入库），想试就 `set QEMU=` 指过去。
4. 防撕裂那层"等一帧稳定再上屏"最多引入 33 ms，相对 300 ms 以上可忽略，不建议动。

一个踩过的坑：测速脚本曾把 QMP 事件写错，按键根本没发出去，"测到"的其实是电池图标变色的时间。此后所有数字都以修正后的脚本为准。

## 5. 目录

```
emulator\setup.cmd / build.cmd / run.cmd / run.py / web-remote.cmd / web-remote.py
emulator\qemu\s5m2.c              板级模型（build.cmd 把它复制进 QEMU 源码树的 hw\arm\）
emulator\tools\patch-qemu-source.py   对 QEMU 源码打补丁（含 SDL 缩放滤镜）
emulator\tools\hostutil.py       ASCII 路径 junction、原子发布、工具链 PATH
emulator\tests\camera-ui.py      无窗口菜单回归（Linux 路径，Windows 未验证）
README-Windows.md                 Windows 使用说明
docs\windows-port-summary.md     本文
```

## 6. 已知问题 / 未解决

1. **两个实例不能共存**：共用 NAND、RTOS 镜像和串口日志，实测后启动的实例会让先启动的那个退出。原因未定位（怀疑与内存见底有关），要测就只开一个。
2. **headless 基准跑不通**：`--display none` 的实例在 RTOS 核起来后静默退出，无错误信息，原因未查。
3. **主机内存吃紧时启动失败**：`cannot set up guest memory 's5m2.ram'` 或 GLib `failed to allocate`，关掉大程序再开即可。16 GB 机器上同时跑 GTA、抖音、微信等很容易撞上。
4. **QEMU 进程无法创建文件**（`screendump`、`pmemsave`、`-D` 日志均 Permission denied），疑似安全软件拦截，需把 `qemu-system-aarch64.exe` 加入信任。
5. 菜单下方有几行只有灰底没有文字，疑为 VG（gc355）画字未模拟；需对照真机确认菜单项。
6. 一次采样看到持续 `helper_stb_mmu` 字节写循环，未定位目标地址，与逐帧绘制无关。
7. `emulator\tools\observe-camera.py` 缺 `import sys` 的问题已修复。

## 7. 后续方向

- 让菜单响应更快只剩两条路，工作量大：给固件重画热点做 TCG 翻译缓存调优（例如调大 TB 缓存），或者在模型里跳过部分不必要的 VG 字体绘制。
- 多实例：给每个实例独立的 NAND/日志副本，或在启动时拒绝共存并提示。
- headless 退出与 GICR `mp-affinity` 根因各需一次单独排查。
