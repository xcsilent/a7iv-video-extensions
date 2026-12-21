use crate::app::{LiveDragTarget, SrawPlayerApp, TrimDragTarget};
use crate::theme::*;
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_pro_timeline(&mut self, ui: &mut egui::Ui) {
        let avail_w = ui.available_width().max(120.0);
        let is_range_ui = self.trim_mode || self.live_mode;
        let h = if is_range_ui { 28.0 } else { 22.0 };
        let (rect, resp) =
            ui.allocate_exact_size(egui::vec2(avail_w, h), egui::Sense::click_and_drag());
        let p = ui.painter_at(rect);

        let handle_pad = if is_range_ui { 11.0 } else { 0.0 };
        let track_h = if is_range_ui { 16.0 } else { 6.0 };
        let track_rect = egui::Rect::from_min_max(
            egui::pos2(rect.left() + handle_pad, rect.center().y - track_h * 0.5),
            egui::pos2(
                (rect.right() - handle_pad).max(rect.left() + handle_pad + 40.0),
                rect.center().y + track_h * 0.5,
            ),
        );
        p.rect_filled(track_rect, 3.0, egui::Color32::from_rgb(32, 36, 46));

        for i in 1..10 {
            let x = track_rect.left() + track_rect.width() * (i as f32 / 10.0);
            p.line_segment(
                [
                    egui::pos2(x, track_rect.top() - 2.0),
                    egui::pos2(x, track_rect.bottom() + 2.0),
                ],
                egui::Stroke::new(1.0_f32, egui::Color32::from_rgb(46, 52, 64)),
            );
        }

        if self.total_frames > 1 {
            let denom = (self.total_frames - 1) as f32;
            let (s, e) = self.active_bounds();
            let x0 = track_rect.left() + track_rect.width() * (s as f32 / denom);
            let x1 = track_rect.left() + track_rect.width() * (e as f32 / denom);

            if self.live_mode {
                let (ls, lk, le) = self.live_window_bounds();
                let lx0 = track_rect.left() + track_rect.width() * (ls as f32 / denom);
                let lxk = track_rect.left() + track_rect.width() * (lk as f32 / denom);
                let lx1 = track_rect.left() + track_rect.width() * (le as f32 / denom);

                let left_h = egui::Rect::from_min_max(
                    egui::pos2(lx0 - 10.0, rect.top() + 1.0),
                    egui::pos2(lx0 + 1.0, rect.bottom() - 1.0),
                );
                let right_h = egui::Rect::from_min_max(
                    egui::pos2(lx1 - 1.0, rect.top() + 1.0),
                    egui::pos2(lx1 + 10.0, rect.bottom() - 1.0),
                );

                if resp.drag_started() || resp.clicked() {
                    if let Some(pos) = resp.interact_pointer_pos() {
                        self.live_previewing = false;
                        self.set_playing(false);
                        // Prioritize KeyPin if close to center pin, otherwise left/right handles, otherwise drag KeyPin (iPhone-style sliding window!)
                        if (pos.x - lxk).abs() <= 10.0 {
                            self.live_drag = LiveDragTarget::KeyPin;
                        } else if (pos.x - left_h.center().x).abs() <= 12.0 {
                            self.live_drag = LiveDragTarget::LeftHandle;
                        } else if (pos.x - right_h.center().x).abs() <= 12.0 {
                            self.live_drag = LiveDragTarget::RightHandle;
                        } else {
                            self.live_drag = LiveDragTarget::KeyPin;
                        }
                    }
                }
                if !resp.dragged() && !resp.clicked() {
                    self.live_drag = LiveDragTarget::None;
                }

                if !self.has_active_job()
                    && (resp.dragged() || resp.clicked())
                    && resp.interact_pointer_pos().is_some()
                {
                    let Some(px) = resp.interact_pointer_pos().map(|p| p.x) else { return; };
                    let frac = ((px - track_rect.left()) / track_rect.width()).clamp(0.0, 1.0);
                    let target = (frac * denom).round() as usize;
                    let fps = self.fps().max(1.0);
                    match self.live_drag {
                        LiveDragTarget::KeyPin | LiveDragTarget::None => {
                            // iPhone-style: moving Key Photo slides the entire 3s window together!
                            self.live_key_frame = target.min(self.total_frames - 1);
                            self.seek_to_frame(self.live_key_frame);
                        }
                        LiveDragTarget::LeftHandle => {
                            let new_s = target.min(self.live_key_frame.saturating_sub(1));
                            let pre_frames = self.live_key_frame.saturating_sub(new_s).max(1);
                            self.live_pre_sec = (pre_frames as f64 / fps).clamp(0.1, 6.0);
                            self.seek_to_frame(new_s);
                        }
                        LiveDragTarget::RightHandle => {
                            let new_e = target
                                .max((self.live_key_frame + 1).min(self.total_frames - 1))
                                .min(self.total_frames - 1);
                            let post_frames = new_e.saturating_sub(self.live_key_frame).max(1);
                            self.live_post_sec = (post_frames as f64 / fps).clamp(0.1, 6.0);
                            self.seek_to_frame(new_e);
                        }
                    }
                }

                let (ls2, lk2, le2) = self.live_window_bounds();
                let lx0 = track_rect.left() + track_rect.width() * (ls2 as f32 / denom);
                let lxk = track_rect.left() + track_rect.width() * (lk2 as f32 / denom);
                let lx1 = track_rect.left() + track_rect.width() * (le2 as f32 / denom);

                // Dim outside window
                if lx0 > track_rect.left() {
                    p.rect_filled(
                        egui::Rect::from_min_max(track_rect.min, egui::pos2(lx0, track_rect.bottom())),
                        2.0,
                        egui::Color32::from_rgba_unmultiplied(10, 12, 16, 175),
                    );
                }
                if lx1 < track_rect.right() {
                    p.rect_filled(
                        egui::Rect::from_min_max(egui::pos2(lx1, track_rect.top()), track_rect.max),
                        2.0,
                        egui::Color32::from_rgba_unmultiplied(10, 12, 16, 175),
                    );
                }

                // Cyan active Live window
                let win_rect = egui::Rect::from_min_max(
                    egui::pos2(lx0, rect.top() + 2.0),
                    egui::pos2(lx1.max(lx0 + 4.0), rect.bottom() - 2.0),
                );
                p.rect_filled(
                    win_rect,
                    2.0,
                    egui::Color32::from_rgba_unmultiplied(56, 189, 248, 42),
                );
                p.line_segment(
                    [win_rect.left_top(), win_rect.right_top()],
                    egui::Stroke::new(2.0_f32, ACCENT_CYAN),
                );
                p.line_segment(
                    [win_rect.left_bottom(), win_rect.right_bottom()],
                    egui::Stroke::new(2.0_f32, ACCENT_CYAN),
                );

                // Left & Right cyan handles
                let lh = egui::Rect::from_min_max(
                    egui::pos2(lx0 - 10.0, rect.top() + 1.0),
                    egui::pos2(lx0 + 1.0, rect.bottom() - 1.0),
                );
                p.rect_filled(lh, egui::Rounding { nw: 4.0, sw: 4.0, ne: 1.0, se: 1.0 }, ACCENT_CYAN);
                p.line_segment(
                    [egui::pos2(lh.center().x, lh.top() + 6.0), egui::pos2(lh.center().x, lh.bottom() - 6.0)],
                    egui::Stroke::new(1.6_f32, BG_CANVAS),
                );

                let rh = egui::Rect::from_min_max(
                    egui::pos2(lx1 - 1.0, rect.top() + 1.0),
                    egui::pos2(lx1 + 10.0, rect.bottom() - 1.0),
                );
                p.rect_filled(rh, egui::Rounding { nw: 1.0, sw: 1.0, ne: 4.0, se: 4.0 }, ACCENT_CYAN);
                p.line_segment(
                    [egui::pos2(rh.center().x, rh.top() + 6.0), egui::pos2(rh.center().x, rh.bottom() - 6.0)],
                    egui::Stroke::new(1.6_f32, BG_CANVAS),
                );

                // Gold Key Photo Pin ("封面帧 ★")
                p.line_segment(
                    [egui::pos2(lxk, rect.top()), egui::pos2(lxk, rect.bottom())],
                    egui::Stroke::new(2.6_f32, ACCENT_AMBER),
                );
                p.circle_filled(egui::pos2(lxk, rect.top() + 4.5), 4.5, ACCENT_AMBER);
                p.circle_stroke(
                    egui::pos2(lxk, rect.top() + 4.5),
                    4.5,
                    egui::Stroke::new(1.2_f32, BG_CANVAS),
                );
            } else if self.trim_mode {
                let left_handle = egui::Rect::from_min_max(
                    egui::pos2(x0 - 11.0, rect.top() + 1.0),
                    egui::pos2(x0 + 1.0, rect.bottom() - 1.0),
                );
                let right_handle = egui::Rect::from_min_max(
                    egui::pos2(x1 - 1.0, rect.top() + 1.0),
                    egui::pos2(x1 + 11.0, rect.bottom() - 1.0),
                );

                // Determine drag target on press
                if resp.drag_started() || resp.clicked() {
                    if let Some(pos) = resp.interact_pointer_pos() {
                        if (pos.x - left_handle.center().x).abs() <= 13.0 {
                            self.trim_drag = TrimDragTarget::LeftHandle;
                            self.set_playing(false);
                        } else if (pos.x - right_handle.center().x).abs() <= 13.0 {
                            self.trim_drag = TrimDragTarget::RightHandle;
                            self.set_playing(false);
                        } else {
                            self.trim_drag = TrimDragTarget::Playhead;
                        }
                    }
                }
                if !resp.dragged() && !resp.clicked() {
                    self.trim_drag = TrimDragTarget::None;
                }

                if !self.has_active_job()
                    && (resp.dragged() || resp.clicked())
                    && resp.interact_pointer_pos().is_some()
                {
                    let Some(px) = resp.interact_pointer_pos().map(|p| p.x) else { return; };
                    let frac = ((px - track_rect.left()) / track_rect.width()).clamp(0.0, 1.0);
                    let target = (frac * denom).round() as usize;
                    match self.trim_drag {
                        TrimDragTarget::LeftHandle => {
                            let max_in = e.saturating_sub(1);
                            let new_in = target.min(max_in);
                            self.in_point = Some(new_in);
                            self.trim_confirm_overwrite = false;
                            self.seek_to_frame(new_in);
                        }
                        TrimDragTarget::RightHandle => {
                            let min_out = (s + 1).min(self.total_frames - 1);
                            let new_out = target.max(min_out).min(self.total_frames - 1);
                            self.out_point = Some(new_out);
                            self.trim_confirm_overwrite = false;
                            self.seek_to_frame(new_out);
                        }
                        TrimDragTarget::Playhead | TrimDragTarget::None => {
                            self.seek_to_frame(target);
                        }
                    }
                }

                // Recompute after drag
                let (s2, e2) = self.active_bounds();
                let x0 = track_rect.left() + track_rect.width() * (s2 as f32 / denom);
                let x1 = track_rect.left() + track_rect.width() * (e2 as f32 / denom);

                // Dim trimmed-out head & tail segments
                if x0 > track_rect.left() {
                    let head_dim = egui::Rect::from_min_max(
                        track_rect.min,
                        egui::pos2(x0, track_rect.bottom()),
                    );
                    p.rect_filled(head_dim, 2.0, egui::Color32::from_rgba_unmultiplied(10, 12, 16, 175));
                }
                if x1 < track_rect.right() {
                    let tail_dim = egui::Rect::from_min_max(
                        egui::pos2(x1, track_rect.top()),
                        track_rect.max,
                    );
                    p.rect_filled(tail_dim, 2.0, egui::Color32::from_rgba_unmultiplied(10, 12, 16, 175));
                }

                // Active keep region with amber frame (iOS style)
                let keep_rect = egui::Rect::from_min_max(
                    egui::pos2(x0, rect.top() + 2.0),
                    egui::pos2(x1.max(x0 + 2.0), rect.bottom() - 2.0),
                );
                p.rect_filled(
                    keep_rect,
                    2.0,
                    egui::Color32::from_rgba_unmultiplied(245, 176, 65, 42),
                );
                p.line_segment(
                    [keep_rect.left_top(), keep_rect.right_top()],
                    egui::Stroke::new(2.2_f32, ACCENT_AMBER),
                );
                p.line_segment(
                    [keep_rect.left_bottom(), keep_rect.right_bottom()],
                    egui::Stroke::new(2.2_f32, ACCENT_AMBER),
                );

                // Left amber handle grip
                let lh = egui::Rect::from_min_max(
                    egui::pos2(x0 - 11.0, rect.top() + 1.0),
                    egui::pos2(x0 + 1.0, rect.bottom() - 1.0),
                );
                p.rect_filled(lh, egui::Rounding { nw: 4.0, sw: 4.0, ne: 1.0, se: 1.0 }, ACCENT_AMBER);
                p.line_segment(
                    [
                        egui::pos2(lh.center().x, lh.top() + 6.0),
                        egui::pos2(lh.center().x, lh.bottom() - 6.0),
                    ],
                    egui::Stroke::new(1.8_f32, BG_CANVAS),
                );

                // Right amber handle grip
                let rh = egui::Rect::from_min_max(
                    egui::pos2(x1 - 1.0, rect.top() + 1.0),
                    egui::pos2(x1 + 11.0, rect.bottom() - 1.0),
                );
                p.rect_filled(rh, egui::Rounding { nw: 1.0, sw: 1.0, ne: 4.0, se: 4.0 }, ACCENT_AMBER);
                p.line_segment(
                    [
                        egui::pos2(rh.center().x, rh.top() + 6.0),
                        egui::pos2(rh.center().x, rh.bottom() - 6.0),
                    ],
                    egui::Stroke::new(1.8_f32, BG_CANVAS),
                );
            } else {
                // Normal playback mode: show subtle In/Out bracket if set
                if self.in_point.is_some() || self.out_point.is_some() {
                    let io_rect = egui::Rect::from_min_max(
                        egui::pos2(x0, track_rect.top() - 3.0),
                        egui::pos2(x1.max(x0 + 2.0), track_rect.bottom() + 3.0),
                    );
                    p.rect_filled(io_rect, 2.0, egui::Color32::from_rgba_unmultiplied(245, 176, 65, 55));
                    p.rect_stroke(io_rect, 2.0, egui::Stroke::new(1.2_f32, ACCENT_AMBER));
                }

                if !self.has_active_job()
                    && (resp.dragged() || resp.clicked())
                    && resp.interact_pointer_pos().is_some()
                {
                    if resp.drag_started() {
                        self.set_playing(false);
                    }
                    let Some(px) = resp.interact_pointer_pos().map(|p| p.x) else { return; };
                    let frac = ((px - track_rect.left()) / track_rect.width()).clamp(0.0, 1.0);
                    let target = (frac * denom).round() as usize;
                    self.seek_to_frame(target);
                }

                let progress = (self.current_frame as f32 / denom).clamp(0.0, 1.0);
                let fill_w = track_rect.width() * progress;
                let fill_rect = egui::Rect::from_min_size(track_rect.min, egui::vec2(fill_w, track_h));
                p.rect_filled(fill_rect, 3.0, ACCENT_CYAN);
            }

            // Playhead needle
            let progress = (self.current_frame as f32 / denom).clamp(0.0, 1.0);
            let hx = track_rect.left() + track_rect.width() * progress;
            p.line_segment(
                [
                    egui::pos2(hx, rect.top() + 1.0),
                    egui::pos2(hx, rect.bottom() - 1.0),
                ],
                egui::Stroke::new(2.0_f32, egui::Color32::WHITE),
            );
            if !self.trim_mode && !self.live_mode {
                p.circle_filled(egui::pos2(hx, track_rect.center().y), 5.5, ACCENT_CYAN);
                p.circle_stroke(
                    egui::pos2(hx, track_rect.center().y),
                    5.5,
                    egui::Stroke::new(1.5_f32, egui::Color32::WHITE),
                );
            }
        }
    }
}
