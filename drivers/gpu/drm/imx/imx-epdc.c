// SPDX-License-Identifier: GPL-2.0-only
/* Atomic KMS frontend for the i.MX8ULP EPDC. */
#include <linux/fb.h>
#include <linux/dma-fence.h>
#include <drm/drm_vblank.h>

#include <drm/drm_atomic.h>
#include <drm/drm_atomic_helper.h>
#include <drm/drm_atomic_state_helper.h>
#include <drm/drm_connector.h>
#include <drm/drm_damage_helper.h>
#include <drm/drm_drv.h>
#include <drm/drm_fb_dma_helper.h>
#include <drm/drm_fourcc.h>
#include <drm/drm_framebuffer.h>
#include <drm/drm_gem_dma_helper.h>
#include <drm/drm_gem_framebuffer_helper.h>
#include <drm/drm_managed.h>
#include <drm/drm_mode_config.h>
#include <drm/drm_prime.h>
#include <drm/drm_probe_helper.h>
#include <drm/drm_property.h>
#include <drm/drm_simple_kms_helper.h>
#include <drm/imx_epdc.h>

struct imx_epdc_drm {
	struct drm_device drm;
	struct device *pxp_dma_dev;
	struct drm_simple_display_pipe pipe;
	struct drm_connector connector;
	struct drm_property *waveform;
	struct drm_display_mode mode;
	struct mxc_epdc_fb_data *epdc;
	bool registered;
	bool needs_full_update;
};

static int imx_epdc_get_modes(struct drm_connector *connector)
{
	struct imx_epdc_drm *epd = container_of(connector, struct imx_epdc_drm, connector);

	return drm_connector_helper_get_modes_fixed(connector, &epd->mode);
}

static const struct drm_connector_helper_funcs imx_epdc_connector_helper_funcs = {
	.get_modes = imx_epdc_get_modes,
};

/* One-shot hint on the atomic transaction containing the damaged plane.
 * Duplicating state clears it so later DRM clients start with AUTO.
 */
struct imx_epdc_connector_state {
	struct drm_connector_state base;
	enum imx_epdc_refresh_policy policy;
};

static void imx_epdc_connector_reset(struct drm_connector *connector)
{
	struct imx_epdc_connector_state *state;

	if (connector->state)
		drm_atomic_helper_connector_destroy_state(connector, connector->state);
	state = kzalloc(sizeof(*state), GFP_KERNEL);
	__drm_atomic_helper_connector_reset(connector, state ? &state->base : NULL);
}

static struct drm_connector_state *
imx_epdc_connector_duplicate_state(struct drm_connector *connector)
{
	struct imx_epdc_connector_state *state;

	state = kzalloc(sizeof(*state), GFP_KERNEL);
	if (!state)
		return NULL;
	__drm_atomic_helper_connector_duplicate_state(connector, &state->base);
	return &state->base;
}

static int imx_epdc_set_property(struct drm_connector *connector,
				 struct drm_connector_state *state,
				 struct drm_property *prop, u64 value)
{
	struct imx_epdc_drm *epd = container_of(connector, struct imx_epdc_drm, connector);
	struct imx_epdc_connector_state *cs =
		container_of(state, struct imx_epdc_connector_state, base);

	if (prop != epd->waveform)
		return -EINVAL;
	cs->policy = value;
	return 0;
}

static int imx_epdc_get_property(struct drm_connector *connector,
				 const struct drm_connector_state *state,
				 struct drm_property *prop, u64 *value)
{
	struct imx_epdc_drm *epd = container_of(connector, struct imx_epdc_drm, connector);

	if (prop != epd->waveform)
		return -EINVAL;
	/* Readback is the default for the next update. */
	*value = 0;
	return 0;
}

static const struct drm_prop_enum_list imx_epdc_waveforms[] = {
	{ IMX_EPDC_AUTO, "Auto" },
	{ IMX_EPDC_DU, "DU" },
	{ IMX_EPDC_GC16_FULL, "GC16_FULL" },
};

static const struct drm_connector_funcs imx_epdc_connector_funcs = {
	.reset = imx_epdc_connector_reset,
	.fill_modes = drm_helper_probe_single_connector_modes,
	.destroy = drm_connector_cleanup,
	.atomic_duplicate_state = imx_epdc_connector_duplicate_state,
	.atomic_set_property = imx_epdc_set_property,
	.atomic_get_property = imx_epdc_get_property,
	.atomic_destroy_state = drm_atomic_helper_connector_destroy_state,
};

static enum drm_mode_status imx_epdc_mode_valid(struct drm_simple_display_pipe *pipe,
						const struct drm_display_mode *mode)
{
	struct imx_epdc_drm *epd = container_of(pipe, struct imx_epdc_drm, pipe);

	return drm_mode_equal(mode, &epd->mode) ? MODE_OK : MODE_BAD;
}

static int imx_epdc_check(struct drm_simple_display_pipe *pipe,
			  struct drm_plane_state *state,
			  struct drm_crtc_state *crtc_state)
{
	struct drm_framebuffer *fb = state->fb;
	struct drm_gem_dma_object *obj;
	u64 addr, end;

	if (!state->visible)
		return 0;

	obj = drm_fb_dma_get_gem_obj(fb, 0);
	/* ePxP reads the linear surface on the i.MX8ULP DMA bus. */
	if (!obj)
		return -EINVAL;

	if (state->src_x || state->src_y ||
	    state->src_w != (crtc_state->mode.hdisplay << 16) ||
	    state->src_h != (crtc_state->mode.vdisplay << 16) ||
	    fb->pitches[0] > U16_MAX ||
	    fb->pitches[0] % fb->format->cpp[0] ||
	    !IS_ALIGNED(fb->offsets[0], 4))
		return -EINVAL;

	addr = (u64)obj->dma_addr + fb->offsets[0];
	end = addr + (u64)fb->pitches[0] * (crtc_state->mode.vdisplay - 1) +
		crtc_state->mode.hdisplay * fb->format->cpp[0] - 1;
	if (end > U32_MAX)
		return -EINVAL;

	return 0;
}

static void imx_epdc_expand_rect(struct drm_rect *dst, const struct drm_rect *src)
{
	if (!drm_rect_visible(dst)) {
		*dst = *src;
		return;
	}
	dst->x1 = min(dst->x1, src->x1);
	dst->y1 = min(dst->y1, src->y1);
	dst->x2 = max(dst->x2, src->x2);
	dst->y2 = max(dst->y2, src->y2);
}

static unsigned int imx_epdc_area(const struct drm_rect *r)
{
	return drm_rect_width(r) * drm_rect_height(r);
}

/* Bound queue depth for fragmented compositor damage. Keep two regions only
 * when separating the two halves of the damage actually reduces pixel work.
 */
static unsigned int imx_epdc_compact_damage(struct drm_plane_state *old,
					    struct drm_plane_state *state,
					    struct drm_rect *clips)
{
	struct drm_atomic_helper_damage_iter iter;
	struct drm_rect halves[2] = {}, rect;
	bool horizontal;
	int midpoint;

	if (!drm_atomic_helper_damage_merged(old, state, &clips[0]))
		return 0;
	horizontal = drm_rect_width(&clips[0]) >= drm_rect_height(&clips[0]);
	midpoint = horizontal ? clips[0].x1 + clips[0].x2 : clips[0].y1 + clips[0].y2;
	drm_atomic_helper_damage_iter_init(&iter, old, state);
	drm_atomic_for_each_plane_damage(&iter, &rect) {
		int center = horizontal ? rect.x1 + rect.x2 : rect.y1 + rect.y2;

		imx_epdc_expand_rect(&halves[center >= midpoint], &rect);
	}
	if (!drm_rect_visible(&halves[0]) || !drm_rect_visible(&halves[1]) ||
	    imx_epdc_area(&halves[0]) + imx_epdc_area(&halves[1]) >= imx_epdc_area(&clips[0]))
		return 1;

	clips[0] = halves[0];
	clips[1] = halves[1];
	return 2;
}

/* Coalesce only when the union is exactly rectangular. Keep the area
 * between separated pen marks or an L-shaped pair untouched.
 */
static unsigned int imx_epdc_merge_clips(struct drm_rect *clips, unsigned int n)
{
	unsigned int i, j;

	for (i = 0; i < n; i++) {
		for (j = i + 1; j < n; ) {
			struct drm_rect bounds = clips[i], overlap = clips[i];
			unsigned int area = imx_epdc_area(&clips[i]) + imx_epdc_area(&clips[j]);

			if (drm_rect_intersect(&overlap, &clips[j]))
				area -= imx_epdc_area(&overlap);
			imx_epdc_expand_rect(&bounds, &clips[j]);
			if (imx_epdc_area(&bounds) != area) {
				j++;
				continue;
			}
			clips[i] = bounds;
			clips[j] = clips[--n];
			j = i + 1;
		}
	}
	return n;
}

static void imx_epdc_set_fence_error(struct drm_crtc_state *crtc, int error)
{
	struct drm_device *drm = crtc->crtc->dev;
	unsigned long flags;

	spin_lock_irqsave(&drm->event_lock, flags);
	if (crtc->event && crtc->event->base.fence)
		dma_fence_set_error(crtc->event->base.fence, error);
	spin_unlock_irqrestore(&drm->event_lock, flags);
}

static void imx_epdc_update(struct drm_simple_display_pipe *pipe,
			    struct drm_plane_state *old_state)
{
	struct imx_epdc_drm *epd = container_of(pipe, struct imx_epdc_drm, pipe);
	struct drm_atomic_state *atomic = old_state->state;
	struct drm_plane_state *state = drm_atomic_get_new_plane_state(atomic, &pipe->plane);
	struct drm_crtc_state *crtc = drm_atomic_get_new_crtc_state(atomic, &pipe->crtc);
	struct drm_connector_state *connector;
	enum imx_epdc_refresh_policy policy = IMX_EPDC_AUTO;
	struct drm_atomic_helper_damage_iter iter;
	struct drm_rect rect;
	struct drm_rect clips[IMX_EPDC_MAX_DAMAGE];
	unsigned int count = 0;
	int idx, ret;

	if (!state->visible || !crtc->active)
		return;
	if (!drm_dev_enter(&epd->drm, &idx)) {
		imx_epdc_set_fence_error(crtc, -ENODEV);
		return;
	}

	connector = drm_atomic_get_new_connector_state(atomic, &epd->connector);
	if (connector)
		policy = container_of(connector, struct imx_epdc_connector_state, base)->policy;
	if (epd->needs_full_update || drm_atomic_crtc_needs_modeset(crtc) ||
	    policy == IMX_EPDC_GC16_FULL) {
		if (policy == IMX_EPDC_DU)
			policy = IMX_EPDC_AUTO;
		drm_rect_init(&clips[count++], 0, 0, epd->mode.hdisplay, epd->mode.vdisplay);
	} else {
		drm_atomic_helper_damage_iter_init(&iter, old_state, state);
		drm_atomic_for_each_plane_damage(&iter, &rect) {
			if (count == ARRAY_SIZE(clips)) {
				count = imx_epdc_compact_damage(old_state, state, clips);
				break;
			}
			clips[count++] = rect;
		}
	}

	if (count) {
		/* Retire the atomic flip only after the affected EPDC LUTs finish. */
		count = imx_epdc_merge_clips(clips, count);
		ret = imx_epdc_drm_refresh(epd->epdc, state->fb, clips, count, policy);
		drm_dbg_kms(&epd->drm, "EPDC batch complete clips=%u status=%d\n", count, ret);
		epd->needs_full_update = ret != 0;
		if (ret) {
			imx_epdc_set_fence_error(crtc, ret);
			drm_err_ratelimited(&epd->drm, "EPDC refresh failed: %d\n", ret);
		}
	}
	drm_dev_exit(idx);
}

static const struct drm_simple_display_pipe_funcs imx_epdc_pipe_funcs = {
	.mode_valid = imx_epdc_mode_valid,
	.check = imx_epdc_check,
	.update = imx_epdc_update,
};

static const struct drm_mode_config_funcs imx_epdc_mode_config_funcs = {
	.fb_create = drm_gem_fb_create_with_dirty,
	.atomic_check = drm_atomic_helper_check,
	.atomic_commit = drm_atomic_helper_commit,
};

static const u32 imx_epdc_formats[] = {
	DRM_FORMAT_RGB565,
	DRM_FORMAT_XRGB8888,
	DRM_FORMAT_R8,
};

DEFINE_DRM_GEM_DMA_FOPS(imx_epdc_fops);

static struct drm_gem_object *imx_epdc_prime_import(struct drm_device *drm,
						    struct dma_buf *dmabuf)
{
	struct imx_epdc_drm *epd = container_of(drm, struct imx_epdc_drm, drm);

	return drm_gem_prime_import_dev(drm, dmabuf, epd->pxp_dma_dev);
}

static void imx_epdc_put_pxp_device(struct drm_device *drm, void *data)
{
	put_device(data);
}

static const struct drm_driver imx_epdc_driver = {
	.driver_features = DRIVER_GEM | DRIVER_MODESET | DRIVER_ATOMIC,
	.fops = &imx_epdc_fops,
	DRM_GEM_DMA_DRIVER_OPS,
	.gem_prime_import = imx_epdc_prime_import,
	.name = "imx-epdc",
	.desc = "i.MX8ULP EPDC",
	.major = 1,
	.minor = 0,
};

struct imx_epdc_drm *imx_epdc_drm_init(struct device *dev,
				     struct mxc_epdc_fb_data *epdc,
				     const struct fb_videomode *mode,
				     struct device *pxp_dma_dev)
{
	struct imx_epdc_drm *epd;
	int ret;

	epd = devm_drm_dev_alloc(dev, &imx_epdc_driver, struct imx_epdc_drm, drm);
	if (IS_ERR(epd))
		return epd;

	epd->pxp_dma_dev = get_device(pxp_dma_dev);
	ret = drmm_add_action_or_reset(&epd->drm, imx_epdc_put_pxp_device, epd->pxp_dma_dev);
	if (ret)
		return ERR_PTR(ret);

	epd->epdc = epdc;
	epd->needs_full_update = true;
	/* The EPDC mode tables store the pixel clock in Hz. */
	epd->mode.clock = mode->pixclock / 1000;
	epd->mode.hdisplay = mode->xres;
	epd->mode.hsync_start = mode->xres + mode->right_margin;
	epd->mode.hsync_end = epd->mode.hsync_start + mode->hsync_len;
	epd->mode.htotal = epd->mode.hsync_end + mode->left_margin;
	epd->mode.vdisplay = mode->yres;
	epd->mode.vsync_start = mode->yres + mode->lower_margin;
	epd->mode.vsync_end = epd->mode.vsync_start + mode->vsync_len;
	epd->mode.vtotal = epd->mode.vsync_end + mode->upper_margin;
	drm_mode_set_name(&epd->mode);

	ret = drmm_mode_config_init(&epd->drm);
	if (ret)
		return ERR_PTR(ret);

	epd->drm.mode_config.funcs = &imx_epdc_mode_config_funcs;
	epd->drm.mode_config.min_width = epd->mode.hdisplay;
	epd->drm.mode_config.min_height = epd->mode.vdisplay;
	epd->drm.mode_config.max_width = epd->mode.hdisplay;
	epd->drm.mode_config.max_height = epd->mode.vdisplay;

	ret = drm_connector_init(&epd->drm, &epd->connector,
				 &imx_epdc_connector_funcs, DRM_MODE_CONNECTOR_Unknown);
	if (ret)
		return ERR_PTR(ret);

	epd->waveform = drm_property_create_enum(&epd->drm, DRM_MODE_PROP_ATOMIC,
						 "EPDC_UPDATE_WAVEFORM", imx_epdc_waveforms,
						 ARRAY_SIZE(imx_epdc_waveforms));
	if (!epd->waveform)
		return ERR_PTR(-ENOMEM);
	drm_object_attach_property(&epd->connector.base, epd->waveform, 0);

	drm_connector_helper_add(&epd->connector, &imx_epdc_connector_helper_funcs);
	ret = drm_simple_display_pipe_init(&epd->drm, &epd->pipe, &imx_epdc_pipe_funcs,
					   imx_epdc_formats, ARRAY_SIZE(imx_epdc_formats),
					   NULL, &epd->connector);
	if (ret)
		return ERR_PTR(ret);

	drm_plane_enable_fb_damage_clips(&epd->pipe.plane);
	drm_mode_config_reset(&epd->drm);

	return epd;
}

int imx_epdc_drm_register(struct imx_epdc_drm *epd)
{
	int ret;

	ret = drm_dev_register(&epd->drm, 0);
	if (!ret)
		epd->registered = true;

	return ret;
}

void imx_epdc_drm_unplug(struct imx_epdc_drm *epd)
{
	if (epd->registered) {
		drm_dev_unplug(&epd->drm);
		drm_atomic_helper_shutdown(&epd->drm);
	}
}
