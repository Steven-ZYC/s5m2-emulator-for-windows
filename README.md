> **来源与维护说明**
>
> 本仓库由 [诉说与海的 Gitee Windows 移植版](https://gitee.com/qq959538810/s5m2-emulator-for-windows) 导入，基线提交为 `d66659df60bb9d6da41b14ae599a3f547b58edee`，保留原始提交历史、作者署名和 `COPYING`。
> 这是该 Windows 版本在 GitHub 上的非官方派生维护仓库（跨平台导入，并非 GitHub 原生 Fork 关系）。本仓库后续提交仅代表本维护者的修改。
> 另见 [wynnmod/s5m2-emulator](https://github.com/wynnmod/s5m2-emulator)：其当前主线主要面向 macOS，与这里的 Windows 移植版有较大差异。

# 在 Windows（CMD）上使用 S5M2 模拟器

本文件说明 Windows 原生的构建与启动方式：全程在 **CMD** 里操作，不需要 WSL、Linux 或 macOS，也不需要运行任何 `.sh` 脚本。原有 macOS 流程（`build.sh` / `run.sh`）保持不变。

这一轮做过什么、为什么这样做、实测数据和遗留问题，见 [docs/windows-port-summary.md](docs/windows-port-summary.md)。

## 1. 准备环境（只需一次）



| 需要                  | 说明                                                                                                                    |
| ------------------- | --------------------------------------------------------------------------------------------------------------------- |
| Windows 10 / 11 x64 | 本机为 i7-13700H，20 线程，已验证                                                                                               |
| Python 3.9+         | 安装时勾选 *Add python.exe to PATH*。[https://www.python.org/downloads/windows/](https://www.python.org/downloads/windows/) |
| MSYS2               | [https://www.msys2.org/](https://www.msys2.org/)，默认装到 `C:\msys64`。使用 UCRT64 工具链                                       |

安装好 MSYS2 后，在 CMD 中执行一次：



```
cd /d "E:\s52\s5m2 - 副本\s5m2-emulator-main"
emulator\setup.cmd
```

`setup.cmd` 会通过 pacman 安装：`toolchain glib2 pixman dtc libjpeg-turbo ninja meson pkgconf python python-pip sdl2-compat lz4`（对应 `mingw-w64-ucrt-x86_64-*`）。本机已经装好，可直接进入下一步。

## 2. 构建 QEMU（含 s5m2 机器模型）



```
emulator\build.cmd
```



* 第一次约 15–30 分钟，之后再运行是增量编译，很快。

* `emulator\build.cmd --configure` 重新跑一遍 QEMU 的 configure。

* 只有 `configure` 这一步由 QEMU 自带的 shell 脚本完成，`build.cmd` 会自动通过 MSYS2 的 `bash.exe` 调它；你在 CMD 里只需要运行 `build.cmd`。

* 产物：`work\qemu-s5m2\build\qemu-system-aarch64.exe`。

### 路径里有中文或空格怎么办

MinGW 的汇编器 / 链接器只认 ASCII 路径。即使仓库放在带中文或空格的目录、Windows 用户名是中文，`build.cmd` 也会自动处理：



* 仓库路径含非 ASCII 字符时，QEMU 源码和编译目录自动放到 `C:\s5m2-work`（可用 `S5M2_WORK_ROOT` 改），编译完成后再把 `qemu-system-aarch64.exe` 复制回 `work\qemu-s5m2\build\`。

* `%TEMP%` 含非 ASCII 字符时，编译期间自动改用 `C:\Windows\Temp`。

* **运行时同样有这个问题**：QEMU 的 `-drive` / `-device loader,file=` 和固件读取 NAND、RTOS、预览图的那些环境变量都打不开含中文的路径（只有 `-kernel` 例外）。`run.cmd` 会在 `C:\s5m2-work\links\` 下自动建目录联接（junction，不需要管理员权限，也不会复制文件），把这些目录映射成纯 ASCII 路径再交给 QEMU。联接目录可以随时删除，下次运行会自动重建。

## 3. 启动



```
emulator\run.cmd --smoke        :: 裸机冒烟测试，应打印 S5M2 MACHINE BOOT OK
emulator\run.cmd --uart-test    :: 串口模型测试，应打印 UART MODEL OK
emulator\run.cmd --full         :: 启动原厂 Linux 固件，看串口启动日志
emulator\run.cmd --camera-ui    :: 打开相机窗口（原厂 V3.7 界面）
emulator\web-remote.cmd        :: 网页遥控器：自动起模拟器并打开控制页（手机也能用，见下文）
```

`run.cmd` 的参数与 `run.sh` **完全相同**：



```
emulator\run.cmd --camera-ui --nand-raw FILE
emulator\run.cmd --camera-ui --preview-rgb FILE
emulator\run.cmd --camera-ui --sd-image FILE
emulator\run.cmd --camera-ui --sd-image2 FILE
emulator\run.cmd --camera-ui --scale-filter nearest     :: 窗口放大时用像素风（默认 linear 平滑）
emulator\run.cmd --full --display none
emulator\run.cmd --full --timeout 20
emulator\run.cmd --full --rtos-payload FILE --ram 512M
emulator\run.cmd --full --rtos-lz4 FILE --ram 512M
emulator\run.cmd --full --patch 4.19.124=4.19.999
emulator\run.cmd --kernel K --dtb D --args "console=ttyUSI0 loglevel=8"
emulator\run.cmd --help
```

首次运行 `--camera-ui` 会自动执行 `emulator\tools\prepare-runtime.py`：从三个分片还原 V3.7 更新包、解密各分区、重建 NAND 和 RTOS 组件，完成后打开 SDL 窗口。

### 网页遥控器（推荐，不用鼠标点 SDL 窗口）

```
emulator\web-remote.cmd            :: 模拟器没开就自动启动它，然后打开控制页 http://127.0.0.1:8765
emulator\web-remote.cmd --lan     :: 手机连同一个 Wi-Fi，用打印出来的 http://<局域网IP>:8765 控制
emulator\web-remote.cmd --no-launch :: 模拟器已经开着，只起控制页
```

页面里有：方向拨盘 + MENU/SET、RETURN、QUICK、回放、连发滚动、半按/全按快门（按住）、模式拨盘（录像/P/A/S/M）、驱动 1/2。
原理是 `run.cmd` 默认带 `-qmp tcp:127.0.0.1:4444`，控制页把按钮转成 QMP `input-send-event` 键事件，模型里 `s5m2_camera_keys` / `s5m2_mode_dial` 再映射成相机按键。端口可用 `run.cmd --qmp-port N` / `S5M2_QMP_PORT` 和 `web-remote.cmd --http-port N` 改。

键盘快捷键（SDL 窗口有焦点时同样可用）：方向键 = 拨盘，Enter = MENU/SET，Esc = RETURN，Tab = QUICK，空格 = 半按，F = 快门，Backspace = 回放，V/P/A/S/M = 模式拨盘，鼠标左键 = MENU/SET，右键 = RETURN，滚轮 = 拨盘。

### 速度：为什么卡，哪些有用哪些没用

画面“卡帧”不是显卡问题（模拟器进程几乎不用 GPU），而是固件每一屏都要靠 CPU 逐条翻译 ARM 指令重画。按下的键到画面变化，耗时取决于当前页面：菜单页约 0.15 秒，时钟设置页（大号字体逐位重画）约 1 秒。这是 TCG 模拟的固有开销，主机侧能做的有限。

实测（i7-13700H，时钟设置页上下键，同一实例）：

| 做法 | 按键 → 画面开始变化 |
| --- | --- |
| 默认调度 | 0.85～1.0 s |
| 钉在 P 核 + 优先级高于正常 | 0.94～1.1 s |
| QEMU 用 `-O3 -march=native` 重编 | 0.85～1.0 s |

也就是说绑核和重编都在误差范围内，没有可感知的提升。绑核/优先级选项保留，可以按需调整：

```
emulator\run.cmd --camera-ui                        :: 默认：pcores + above
emulator\run.cmd --camera-ui --affinity all         :: 允许调度到所有核心
emulator\run.cmd --camera-ui --affinity 0xFF        :: 自己指定 CPU 掩码（逻辑核 0-7）
emulator\run.cmd --camera-ui --priority high        :: 优先级：normal / above（默认）/ high
```

模拟器一次要申请 4.5 GB 内存；主机内存吃紧时会报 `cannot set up guest memory 's5m2.ram'` 直接退出，先关掉占内存的大程序再启动。不要同时开两个模拟器实例：它们共用 NAND、RTOS 镜像和串口日志，实测后启动的实例会让先启动的那个退出。

### 回放一张照片



```
if not exist work\nand mkdir work\nand
python emulator\tools\make-sd-card.py --photo emulator\tests\fixtures\P1000001.JPG work\nand\playback.raw
emulator\run.cmd --camera-ui --sd-image work\nand\playback.raw
```

### 给取景页提供固定画面（八色色条）



```
if not exist work\nand mkdir work\nand
python -c "from pathlib import Path; colors=('e0e0e0','dddd34','30d6d6','31d735','d836da','d73636','2f32d7','272727'); row=b''.join(bytes.fromhex(c)*120 for c in colors); Path(r'work\nand\bars.rgb').write_bytes(row*640)"
emulator\run.cmd --camera-ui --preview-rgb work\nand\bars.rgb
```

### 退出与日志



* 关闭窗口，或在启动它的 CMD 窗口按 `Ctrl+C`。

* 串口日志默认追加到 `work\qemu-s5m2\run.log`，`set S5M2_LOG=其他路径` 可改。

## 4. 环境变量（与 run.sh 同名）



| 变量                                                                    | 作用                                       |
| --------------------------------------------------------------------- | ---------------------------------------- |
| `QEMU`                                                                | 指定其他 `qemu-system-aarch64.exe`           |
| `S5M2_LOG`                                                            | 串口日志文件                                   |
| `S5M2_TIMEOUT`                                                        | 非 0 时运行 N 秒后自动结束（等同 `--timeout`）         |
| `S5M2_SMP`                                                            | CPU 核数，默认 4                              |
| `S5M2_DISPLAY`                                                        | 默认显示后端；`--camera-ui` 在 Windows 下默认 `sdl` |
| `S5M2_SDL_SCALE`                                                     | SDL 纹理缩放滤镜：`linear`（默认）/`nearest`/`best`，等价于 `--scale-filter` |
| `S5M2_AFFINITY` / `S5M2_PRIORITY`                                    | CPU 亲和掩码（`pcores` 默认/`all`/`0xMASK`）与优先级（`above` 默认/`high`/`normal`），等价于 `--affinity` / `--priority` |
| `S5M2_RTOS` / `S5M2_RTOS_PAYLOAD` / `S5M2_RTOS_LZ4` / `S5M2_NAND_RAW` | 预设对应参数                                   |
| `MSYS2_ROOT` / `MSYS2_ENV`                                            | MSYS2 位置（默认 `C:\msys64`）与环境（默认 `ucrt64`） |

`build.cmd` 另外支持：`BUILD_DIR`、`QEMU_SOURCE`、`S5M2_WORK_ROOT`、`S5M2_BUILD_JOBS`、`S5M2_SDL`（默认 1）、`S5M2_PLUGINS`（默认关）、`S5M2_CONFIGURE_EXTRA`。

## 5. 改动一览

新增（Windows 入口与跨平台辅助）：



* `emulator\setup.cmd` —— 安装 MSYS2 依赖

* `emulator\build.cmd` —— `build.sh` 的 CMD 版

* `emulator\run.cmd` —— `run.sh` 的 CMD 入口（调用 `run.py`）

* `emulator\run.py` —— `run.sh` 的跨平台移植，参数一一对应

* `emulator\tools\fdtlib.py` —— 纯 Python 的 DTB 读写，替代 `dtc`/`fdtput`

* `emulator\tools\hostutil.py` —— 文件锁、QMP 套接字（Windows 用 TCP）、临时目录、非 ASCII 路径的目录联接（`ascii_alias`）等宿主差异

* `emulator\tools\patch-meson.py` —— 原 `build.sh` 内嵌的 meson.build 补丁

* `emulator\tools\patch-qemu-source.py` —— Windows 专用源码补丁：QEMU 的 `scripts/symlink-install-tree.py` 要创建符号链接（需要开发者模式或管理员），改为 NTFS 硬链接，无需任何系统设置

修改为跨平台（macOS 行为不变）：



* `emulator\tools\prepare_dtb.py` —— 改用 `fdtlib`，不再依赖 `dtc`

* `emulator\tools\prepare-runtime.py`、`v37-nand.py` —— 文件锁、临时文件、C 解码器的编译方式适配 Windows（自动用 MSYS2 的 gcc，失败则回退纯 Python AES）

* `emulator\tools\rtos-lz4.py` —— 可找到 MSYS2 的 `liblz4.dll`

* `emulator\tools\verify-rtos-patch.py`、`observe-camera.py`、`emulator\tests\*.py` —— QMP/QTest 在 Windows 走 `tcp:127.0.0.1:端口`，`/tmp` 改为系统临时目录

* `vendor\unpack-qemu.py` —— Windows 下用 Python 解包源码（7 个 Linux 专用符号链接改为复制）

未移植（依赖 Linux/macOS 工具）：`emulator\tools\mkdiag-rootfs.sh` 需要 `mksquashfs`/`unsquashfs`；`emulator\plugins\*.c` 的 TCG 插件按需自行编译（`build.cmd` 默认不启用插件，`set S5M2_PLUGINS=1` 可开）。

## 6. 常见问题

**直接运行&#x20;**`qemu-system-aarch64.exe`**&#x20;报缺少 DLL** —— 编译出的 QEMU 动态链接 MSYS2 的 glib、pixman 等。`run.cmd` 会自动把 `C:\msys64\ucrt64\bin` 加进 PATH；手动运行前先 `set PATH=C:\msys64\ucrt64\bin;%PATH%`。

**窗口打不开 / 提示不支持 sdl** —— 用 `--display none` 先验证固件是否启动；或确认 `setup.cmd` 装了 `sdl2-compat`，并重新 `emulator\build.cmd --configure`。

`py`**&#x20;不存在** —— `run.cmd`/`build.cmd` 优先用 `py -3`，没有则用 `python`；两者都没有时请重装 Python 并勾选加入 PATH。

**电脑上还装了别的 MinGW / WinLibs gcc（winget 装的 BrechtSanders.WinLibs 等）** —— `build.cmd` 会自动把 `WinLibs`、`BrechtSanders`、`w64devkit`、`tdm-gcc` 目录从本次编译的 PATH 里剔除。原因：Meson 只要发现 PATH 上有 `ccache.exe` 就会用它包一层编译器，而 WinLibs 自带的那个 ccache 已损坏且路径含中文，会让 configure 后的 ninja 重新生成阶段报 `UnicodeDecodeError`。如果 `build.ninja` 里残留了 `ccache`，`build.cmd` 会自动重新 configure。

**编译到一半报&#x20;**`'QEMU_PKGVERSION' undeclared`**，或&#x20;**`build\qemu-version.h`**&#x20;是 0 字节** —— 说明 MSYS2 里的 Meson 被改过（之前有尝试往 `meson_exe.py` 里塞了用 PowerShell 包一层命令的补丁，会把所有生成文件的输出吃掉）。检查：`C:\msys64\usr\bin\bash.exe -lc "pacman -Qkk mingw-w64-ucrt-x86_64-meson"`，有 `mismatch` 就重装该包：`pacman -S mingw-w64-ucrt-x86_64-meson`，然后 `emulator\build.cmd --configure`。