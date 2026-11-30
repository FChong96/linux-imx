/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __DRM_IMX_EPDC_H__
#define __DRM_IMX_EPDC_H__

#include <linux/types.h>

struct device;
struct drm_framebuffer;
struct drm_rect;
struct fb_videomode;
struct imx_epdc_drm;
struct mxc_epdc_fb_data;

#define IMX_EPDC_MAX_DAMAGE 16

enum imx_epdc_refresh_policy {
	IMX_EPDC_AUTO,
	IMX_EPDC_DU,
	IMX_EPDC_GC16_FULL,
};

struct imx_epdc_drm *imx_epdc_drm_init(struct device *dev,
				     struct mxc_epdc_fb_data *epdc,
				     const struct fb_videomode *mode,
				     struct device *pxp_dma_dev);
int imx_epdc_drm_register(struct imx_epdc_drm *epd);
void imx_epdc_drm_unplug(struct imx_epdc_drm *epd);
int imx_epdc_drm_refresh(struct mxc_epdc_fb_data *epdc,
			 struct drm_framebuffer *fb,
			 const struct drm_rect *damage, unsigned int count,
			 enum imx_epdc_refresh_policy policy);
#endif
