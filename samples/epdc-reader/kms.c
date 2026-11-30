// SPDX-License-Identifier: MIT
/* Standalone helper for the single-pipe i.MX EPDC; the fd owns GEM handles. */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <linux/sync_file.h>
#include <sys/ioctl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>

static void die(const char *what)
{
	perror(what);
	exit(EXIT_FAILURE);
}

static int open_epdc(void)
{
	int i;

	for (i = 0; i < 16; i++) {
		drmVersionPtr ver;
		char path[64];
		int fd;

		snprintf(path, sizeof(path), "/dev/dri/card%d", i);
		fd = open(path, O_RDWR | O_CLOEXEC);
		if (fd < 0)
			continue;
		ver = drmGetVersion(fd);
		if (ver && !strcmp(ver->name, "imx-epdc")) {
			drmFreeVersion(ver);
			fprintf(stderr, "EPDC device %s\n", path);
			return fd;
		}
		drmFreeVersion(ver);
		close(fd);
	}
	errno = ENODEV;
	die("imx-epdc card");
	return -1;
}

static uint32_t property(int fd, uint32_t id, uint32_t type, const char *name)
{
	drmModeObjectPropertiesPtr ps = drmModeObjectGetProperties(fd, id, type);
	unsigned int i;

	if (!ps)
		die("drmModeObjectGetProperties");
	for (i = 0; i < ps->count_props; i++) {
		drmModePropertyPtr p = drmModeGetProperty(fd, ps->props[i]);
		uint32_t result = 0;

		if (p && !strcmp(p->name, name))
			result = p->prop_id;
		drmModeFreeProperty(p);
		if (result) {
			drmModeFreeObjectProperties(ps);
			return result;
		}
	}
	drmModeFreeObjectProperties(ps);
	errno = ENOENT;
	die(name);
	return 0;
}

static void add(drmModeAtomicReqPtr req, uint32_t obj, uint32_t prop, uint64_t val)
{
	if (drmModeAtomicAddProperty(req, obj, prop, val) < 0)
		die("drmModeAtomicAddProperty");
}

static void set(int fd, drmModeAtomicReqPtr req, uint32_t obj, uint32_t type,
		const char *name, uint64_t val)
{
	add(req, obj, property(fd, obj, type, name), val);
}

static int fd;
static uint32_t crtc, conn, plane, mode_blob, fb[2], damage_prop, fb_prop, waveform_prop;
static uint32_t out_fence_prop;
static int width, height, active;

void reader_open(int *w, int *h)
{
	fd = open_epdc();
	if (drmSetClientCap(fd, DRM_CLIENT_CAP_ATOMIC, 1) || drmSetMaster(fd))
		die("exclusive DRM master (stop Weston first)");
	drmModeResPtr res = drmModeGetResources(fd);
	drmModePlaneResPtr planes = drmModeGetPlaneResources(fd);
	if (!res || !planes || res->count_crtcs != 1 || res->count_connectors != 1 ||
	    planes->count_planes != 1) {
		errno = ENODEV;
		die("expected single EPDC display pipe");
	}
	crtc = res->crtcs[0];
	conn = res->connectors[0];
	plane = planes->planes[0];
	drmModeFreeResources(res);
	drmModeFreePlaneResources(planes);
	drmModeConnectorPtr out = drmModeGetConnector(fd, conn);
	if (!out || out->count_modes != 1) {
		errno = ENODEV;
		die("expected one panel mode");
	}
	if (drmModeCreatePropertyBlob(fd, &out->modes[0], sizeof(out->modes[0]), &mode_blob))
		die("mode blob");
	*w = width = out->modes[0].hdisplay;
	*h = height = out->modes[0].vdisplay;
	drmModeFreeConnector(out);
	out_fence_prop = property(fd, crtc, DRM_MODE_OBJECT_CRTC, "OUT_FENCE_PTR");
	waveform_prop = property(fd, conn, DRM_MODE_OBJECT_CONNECTOR, "EPDC_UPDATE_WAVEFORM");
	fb_prop = property(fd, plane, DRM_MODE_OBJECT_PLANE, "FB_ID");
	damage_prop = property(fd, plane, DRM_MODE_OBJECT_PLANE, "FB_DAMAGE_CLIPS");
}

void *reader_buffer(int i, int *stride)
{
	struct drm_mode_create_dumb dumb = { .width = width, .height = height, .bpp = 8 };
	if (drmIoctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &dumb))
		die("allocate R8");
	struct drm_mode_map_dumb map = { .handle = dumb.handle };
	uint32_t handles[4] = { dumb.handle }, pitches[4] = { dumb.pitch }, offsets[4] = {};
	if (drmIoctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &map) ||
	    drmModeAddFB2(fd, width, height, DRM_FORMAT_R8, handles, pitches, offsets, &fb[i], 0))
		die("map/add R8");
	void *p = mmap(NULL, dumb.size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, map.offset);
	if (p == MAP_FAILED)
		die("mmap R8");
	*stride = dumb.pitch;
	fprintf(stderr, "R8 buffer %d fb=%u pitch=%u\n", i, fb[i], dumb.pitch);
	return p;
}

static int present(int i, const struct drm_mode_rect *rects, unsigned count, int policy, int async)
{
	int fence = -1, flags = active ? 0 : DRM_MODE_ATOMIC_ALLOW_MODESET;
	uint32_t blob;
	if (drmModeCreatePropertyBlob(fd, rects, count * sizeof(*rects), &blob))
		die("damage blob");
	drmModeAtomicReqPtr r = drmModeAtomicAlloc();
	if (!r)
		die("atomic allocation");
	if (!active) {
		set(fd, r, conn, DRM_MODE_OBJECT_CONNECTOR, "CRTC_ID", crtc);
		set(fd, r, crtc, DRM_MODE_OBJECT_CRTC, "MODE_ID", mode_blob);
		set(fd, r, crtc, DRM_MODE_OBJECT_CRTC, "ACTIVE", 1);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "CRTC_ID", crtc);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "SRC_X", 0);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "SRC_Y", 0);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "SRC_W", (uint64_t)width << 16);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "SRC_H", (uint64_t)height << 16);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "CRTC_X", 0);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "CRTC_Y", 0);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "CRTC_W", width);
		set(fd, r, plane, DRM_MODE_OBJECT_PLANE, "CRTC_H", height);
	}
	if (policy)
		add(r, conn, waveform_prop, policy);
	if (async) {
		add(r, crtc, out_fence_prop, (uintptr_t)&fence);
		flags |= DRM_MODE_ATOMIC_NONBLOCK;
	}
	add(r, plane, fb_prop, fb[i]);
	add(r, plane, damage_prop, blob);
	int error = drmModeAtomicCommit(fd, r, flags, NULL) ? errno : 0;
	if (!error)
		active = 1;
	drmModeAtomicFree(r);
	drmModeDestroyPropertyBlob(fd, blob);
	if (error) {
		if (fence >= 0)
			close(fence);
		return -error;
	}
	return async ? fence : 0;
}

void reader_present_waveform(int i, int x, int y, int w, int h, int direct_update)
{
	struct drm_mode_rect rect = { x, y, x + w, y + h };
	int ret = present(i, &rect, 1, direct_update, 0);

	if (ret < 0) {
		errno = -ret;
		die("blocking EPDC commit");
	}
}

int reader_submit(int i, const struct drm_mode_rect *rects, unsigned count, int policy)
{
	return present(i, rects, count, policy, 1);
}

int reader_fence_status(int fence)
{
	struct sync_file_info info = {};

	if (ioctl(fence, SYNC_IOC_FILE_INFO, &info))
		return -errno;
	return info.status;
}
