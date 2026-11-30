# Qt reading and handwriting on the i.MX8ULP EVK

The PySide6 sample uses QPainter to draw three short pages, a grayscale ramp, two optical reference patches and a writing area on a 1024 × 758 grayscale QImage. It uses the board's DejaVu fonts. Turn pages, replay a handwritten “hello”, or attach an absolute-position pen. Turning a page clears its notes in this sample. Changing the dithering mode preserves the current strokes.

## Run on the EVK

From a root serial console, select the existing “Local EPDC DU” U-Boot entry for DRM or “Local 6.18.37 with EPDC” for fbdev. Both use the same root filesystem. For the installed example, run:

```sh
cd /home/root/epdc-reader-du
./run.sh --backend drm --hold 3
```

Type a command and press Enter. Use `n` or `p` to turn pages, `s` to replay a stroke, `c` to erase the notes and `d` to cycle page dithering. The `b` and `w` commands fill the left patch with black or white. The `g` command runs a white–black–white sequence. The right patch stays white. Use `q` to quit. The launcher restores any Weston service or socket that was active before it took control of the display. For the fbdev boot entry, use `--backend fb`.

Find an absolute-position pen or touchscreen in `/proc/bus/input/devices` and pass `--input /dev/input/eventN`. Use `--rotate 90`, `180` or `270` to match the mounting orientation. The sample accepts ABS_X/Y with BTN_TOUCH or the first type-B multitouch slot. Writing is confined to the notes area. The sample timestamps strokes against the monotonic input-event clock and coalesces points that arrive during an update. It supports one fixed-width pen.

## Compare the two display backends

The application keeps an unquantized grayscale image. It quantizes dirty rectangles using a 4 × 4 Bayer matrix anchored to panel coordinates. Use `--dither bayer16` for 16-level ordered dithering, `gray16` for nearest-level quantization or `bw` for ordered black-and-white dithering. Pen strokes and erasures bypass page dithering. They use pure black and white and request DU for their rectangles.

DRM uses two independent linear R8 dumb framebuffers. Before writing the new dirty rectangle, the sample copies the preceding damage from the current target image into the back buffer. It swaps buffers after the blocking atomic commit. FB_DAMAGE_CLIPS describes changes since the last frame shown. Page turns cover the full screen and writing covers the pen segment and its antialiasing margin.

The fbdev backend expands the same gray values to RGB565, writes the mapped framebuffer, submits the same rectangle with MXCFB_SEND_UPDATE and waits with MXCFB_WAIT_FOR_UPDATE_COMPLETE. Both paths use PARTIAL and ambient temperature. Pages, dithering changes and reference patches request AUTO. Writing and erasing notes request DU. DRM sends EPDC_UPDATE_WAVEFORM=DU (1) and FB_DAMAGE_CLIPS in the same commit. Omitting the property requests Auto (0), and reads return 0. Modesets and recovery redraws use AUTO in the basic example. The original example works with earlier versions of the DRM driver. The EVK fbdev mode table maps DU to slot 1. Verify the panel waveform table before selecting A2. A page-sized damage clip can still use a partial waveform.

Run the replay under each kernel, setting the backend on the first line. Three rounds per dithering mode produce three page turns, 18 partial pen updates, nine reference-patch updates and one initialization frame. Match panel history, power and temperature before each run. Run compare.py when all six CSVs are available.

```sh
backend=drm
cd /home/root/epdc-reader-du
for mode in bayer16 gray16 bw; do
    ./run.sh --backend "$backend" --replay --dither "$mode" --rounds 3 > "$backend-$mode.csv"
done
python3 compare.py .
```

The CSV field `waveform_request` records the application's request. The DRM EPDC submit log shows the programmed mode. `prepare_ms` includes Qt drawing, application dithering and buffer writes. `present_ms` covers the blocking atomic commit or the fbdev send and marker wait. `total_ms` ends when the driver reports completion. Live pen input also records `input_to_done_ms` from the earliest input report in the batch. Replays leave this field empty. Hashing happens after timing. The comparison verifies targets, rectangles, sample counts and R8 buffer alternation before reporting medians.

## Measure ghosting

Start with both patches white on the same page and dithering mode. Type `b`, wait for the left patch to turn black, then type `w` and compare it with the white reference. Use `g` and `--hold 3` to repeat. Keep lighting, exposure, angle, delay and panel history consistent. To inspect thin-stroke erasure, replay a stroke with `s` and clear it with `c`.

For measurements, fix the camera position, exposure and white balance. Record both patches in the initial white state, after black and at a fixed delay after erasure. Sample their centers. Let Δ be the reference brightness minus the test patch brightness. Estimate the residual fraction as (Δ_erased − Δ_initial) / (Δ_black − Δ_initial). Report the sampling delay and check that the denominator exceeds the noise level. Measuring first visible change or pen-to-ink latency requires recording the trigger and optical response together.

## Rebuild

The EVK requires Linux AArch64, PySide6, NumPy, libdrm and the Qt offscreen platform plugin. The layout targets this panel. To rebuild libreader-kms.so, run make in this directory on AArch64 Linux or with a target sysroot, a C compiler, pkg-config and libdrm headers. The prebuilt sample includes the library.

## Asynchronous DRM and PDF annotation

On the prepared EVK, select “Local EPDC async” for a single boot, change to /home/root/epdc-reader-async and run:

```sh
./run.sh --pdf sample.pdf --refresh-pages 6
```

Qt PDF renders one page at a time. Use `n` and `p` to turn pages, `s` to replay a stroke in the center, `u` to undo the most recent stroke, `r` for a full-screen GC16 refresh and `q` to quit. Pass `--input /dev/input/eventN` for an absolute-position pen. The three bottom touch areas select the previous page, a quality refresh and the next page. The default is manual quality refresh. Use `--refresh-pages N` to request one every N page turns. A writable SQLite sidecar stores strokes in PDF page coordinates and restores them by document SHA-256 and page number. Use `--database` to select its location.

The PDF reader keeps one NONBLOCK commit in flight and waits on OUT_FENCE_PTR. During the waveform it continues to accept pen input into the application image and accumulates damage. It alternates R8 buffers after a successful fence. A fence error triggers a full redraw and repeated recovery failure terminates with an error. DU requires binary old and new pixels throughout the stroke rectangle. Grayscale transitions use Auto. Page turns use Auto. A quality refresh sets EPDC_UPDATE_WAVEFORM=GC16_FULL (2), and the driver expands it to full screen using the panel's GC16 slot and UPDATE_MODE_FULL. A subsequent binary stroke can request DU. The entire framebuffer must contain valid pixels even for small damage clips.

The kernel merges duplicates, contained rectangles and edge-aligned rectangles that form a single rectangle without adding pixels. It preserves distant rectangles and retains its limit of 16 damage regions. The manual and periodic refresh controls follow KOReader's reading workflow.
