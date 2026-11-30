# i.MX8ULP EVK 的 Qt 电子书和手写实验

示例用 PySide6 的 QPainter 在 1024 × 758 的灰阶 QImage 上排版三页短篇、灰阶带、光学对照框和笔记区。可以翻页、回放一笔写成的 “hello”，也可以接绝对坐标 USB 笔。默认使用板上已有的 DejaVu 字体。每次切页会清空笔记；在同一页切换抖动会保留笔迹。

## 上板操作

在串口以 root 登录。选择 U-Boot 的 “Local EPDC DU” 启动 DRM，或 “Local 6.18.37 with EPDC” 启动原 fb 驱动。启动菜单按显示名称选择；两者共用 rootfs。板上现成目录为 `/home/root/epdc-reader-du`。

```sh
cd /home/root/epdc-reader-du
./run.sh --backend drm --hold 3
```

在串口输入命令并回车。指令 `n` 和 `p` 翻页，`s` 回放手写，`c` 清空笔记，`d` 轮换抖动，`b` 和 `w` 分别把左侧测试框填黑或擦白，`g` 播放白、黑、白序列，`q` 退出。右框保持白色。运行期间应用独占显示，退出后启动脚本恢复进入时已运行的 Weston 服务和 socket。原 fb 启动项使用同一命令并改为 `--backend fb`。

如已连接绝对坐标的 USB 笔或触摸屏，从 `/proc/bus/input/devices` 识别对应的 event 设备，加上 `--input /dev/input/eventN`。可加 `--rotate 90`、`180` 或 `270` 匹配安装方向。此实现处理 ABS_X/Y 加 BTN_TOUCH 或 type-B 多点触摸的第一个 slot，书写限制在页面下方笔记区。笔迹按 Linux 输入事件的单调时钟记录，显示更新期间积累的轨迹会合并到下次局刷。鼠标相对坐标、压感调节及多指书写不在此示例范围内。

## 两种输出如何比较

应用保留未量化灰阶，按面板坐标锚定 4 × 4 Bayer 矩阵，仅在脏区执行量化。可用 `--dither bayer16` 测试 16 阶有序抖动，`gray16` 使用最近 16 阶，`bw` 使用黑白有序抖动。这些映射只用于书页。笔记区以纯黑实线绘制在白底上，写入和擦除均绕过应用抖动，并对笔迹矩形单独请求 DU。切换书页灰阶后笔迹仍为黑白。

DRM 使用两张独立线性 R8 dumb framebuffer。每次写后缓冲时，从当前目标灰阶图补上该缓冲落后的上一笔脏区，再写本次区域。blocking atomic commit 完成后才交换缓冲。传入 FB_DAMAGE_CLIPS 的是相对上次上屏的变化区。翻页提交全屏，书写只提交带抗锯齿边界的笔段矩形。

fb 使用 mxc_epdc_fb 的 RGB565 mmap，将相同量化值扩展为 RGB565，按同一矩形调用 MXCFB_SEND_UPDATE，再等 MXCFB_WAIT_FOR_UPDATE_COMPLETE。两条路径均使用 PARTIAL 更新和环境温度。书页、灰阶切换和光学对照框使用 AUTO，手写和清除笔记使用 DU。DRM 将 connector 枚举属性 EPDC_UPDATE_WAVEFORM 的 DU（1）与 FB_DAMAGE_CLIPS 放在同一个 atomic commit。省略属性表示本次为 Auto（0），读回为 0；模式设置和错误后的强制重绘使用 AUTO。旧版 DRM 内核可运行原版示例。fb 取本 EVK 当前模式表的 DU 槽位 1。A2 需要另行核实该屏波形文件的模式映射。全屏翻页表示矩形覆盖全屏，不能据此推定使用了清屏波形。

在两个内核上分别运行下面的回放，替换第一行的 backend。目录中集齐六个 CSV 后运行 compare.py。每种抖动三轮产生 3 次翻页、18 个手写局刷和 9 次测试框更新，另有一帧初始化。每次测量前应使用相同的面板初始画面、供电和温度条件。

```sh
backend=drm
cd /home/root/epdc-reader-du
for mode in bayer16 gray16 bw; do
    ./run.sh --backend "$backend" --replay --dither "$mode" --rounds 3 > "$backend-$mode.csv"
done
python3 compare.py .
```

CSV 的 waveform_request 记录应用本次请求的波形。实际编程值可从 DRM 的 EPDC submit 日志验证。prepare_ms 包含 Qt 绘图、应用抖动和目标缓冲写入。present_ms 为 DRM 阻塞提交或 fb 发送加等待 marker 的耗时。total_ms 为从开始处理该批次到驱动报告完成。回放的 input_to_done_ms 留空，只有实时笔事件才记录从本批最早内核输入报告到更新完成的时间。哈希在计时结束后计算；compare.py 会核对每帧的目标图、矩形、样本数和 R8 交替顺序，再报告中位数。

## 如何看残影

在同一页、同一抖动模式下，先让左右框均为白色。输入 b，待左框变黑；输入 w，观察左框与右侧白框的差异。也可用 g 和 --hold 3 重复该序列。对比两版驱动时保持照明、曝光、视角、等待时间和面板历史一致。另可在同一页先回放 s，再用 c 单独观察细笔画擦除后的残影。

定量拍摄时固定相机，关闭自动曝光及白平衡。记录测试框初白、黑、擦白后同一时刻的画面，用两个框的中心区域计算平均亮度，避开边框。设 Δ 为该帧“参照框亮度减测试框亮度”，残影比例可取 (Δ擦白 − Δ初白) / (Δ黑 − Δ初白)。分母应明显高于噪声，并同时写明擦白后的采样时间。估算首个可见变化或笔尖到墨迹的延迟需要拍到触发动作和屏幕响应，内核完成时间不能代替该读数。

## 重新构建

板上运行需要 Linux ARM64、PySide6、NumPy、libdrm 运行库和可用的 Qt offscreen 平台插件。Python 面板布局针对这块 EVK。重新编译 DRM 辅助库时在 ARM64 Linux 或已启用目标 sysroot 的环境中安装 C 编译器、pkg-config 和 libdrm 开发头文件，在本目录运行 make。预编译包中已包含 libreader-kms.so。应用和库不需要修改设备树或重编内核。

## 异步 DRM 和 PDF 批注

在 EVK 一次性选择 “Local EPDC async”，进入 /home/root/epdc-reader-async 后运行：

```sh
./run.sh --pdf sample.pdf --refresh-pages 6
```

Qt PDF 按页渲染。n/p 翻页，s 在页面中心回放笔迹，u 撤销本页末笔，r 请求一次全屏 GC16 质量刷新，q 退出。可附加 --input /dev/input/eventN 使用绝对坐标笔。底部三块点击区域分别为上一页、质量刷新、下一页。--refresh-pages N 每翻 N 页请求质量刷新，默认仅手动请求。笔迹以 PDF 页面坐标写入本地 SQLite，按文档内容 SHA-256 和页号恢复。--database 可指定数据库位置；文件需在可写存储上。此版本按页适配屏幕、支持撤销整笔，批注保存在旁库中。

PDF 阅读端使用单个在途 NONBLOCK 提交和 OUT_FENCE_PTR。面板刷新期间继续接收笔点，只修改应用图像和待提交脏区。成功 fence 后交替使用两张 R8 显存。错误 fence 触发一次全屏重绘；连续恢复失败会结束并报告。DU 仅用于新旧像素均为黑白的笔迹矩形，涉及灰阶底图时用 Auto。翻页请求 Auto，质量刷新在该次 atomic 请求中设置 EPDC_UPDATE_WAVEFORM=GC16_FULL（枚举 2），驱动扩展至整屏并使用面板映射的 GC16 和 UPDATE_MODE_FULL。质量刷新后的下一笔可继续请求 DU。即使当前提交的 damage 很小，提交者也须保证 framebuffer 整幅图有效。

重复、包含和边对齐且能无损拼成矩形的 damage 在内核合并，保留相距较远的区域。原先超过 16 个脏区的限流规则继续适用。刷新策略参考 KOReader 用户指南中的手动刷新、按翻页次数刷新；当前上层是 Qt PDF 阅读端。
