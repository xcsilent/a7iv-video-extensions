use std::path::PathBuf;
use crate::app::SrawPlayerApp;
use crate::live_photo::{LiveAiDenoiseMode, LiveFormat, LiveResolution};
use crate::theme::*;
use crate::vfs_mount::open_in_file_manager;
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_live_bar(&mut self, ui: &mut egui::Ui) {
        if !self.live_mode && self.live_job.is_none() && self.last_live_outcome.is_none() {
            return;
        }
        let Some(meta) = self.meta.as_ref() else {
            return;
        };
        let (start_f, key_f, end_f) = self.live_window_bounds();
        let fps = meta.fps().max(1.0);
        let actual_pre = key_f.saturating_sub(start_f) as f64 / fps;
        let actual_post = end_f.saturating_sub(key_f) as f64 / fps;
        let total_sec = (end_f.saturating_sub(start_f) + 1) as f64 / fps;
        let total_f = end_f.saturating_sub(start_f) + 1;

        let mut trigger_export = false;
        let mut trigger_cancel = false;
        let mut trigger_preview = false;
        let mut open_dir_path: Option<PathBuf> = None;
        let mut clear_outcome = false;

        egui::Frame::none()
            .fill(BG_CARD)
            .rounding(6.0)
            .inner_margin(egui::Margin::symmetric(10.0, 7.0))
            .stroke(egui::Stroke::new(
                1.0_f32,
                egui::Color32::from_rgba_unmultiplied(56, 189, 248, 125),
            ))
            .show(ui, |ui| {
                // Row 1: Badge + Key photo readout + Duration presets
                ui.horizontal_wrapped(|ui| {
                    egui::Frame::none()
                        .fill(ACCENT_CYAN_DIM)
                        .rounding(4.0)
                        .inner_margin(egui::Margin::symmetric(6.0, 2.0))
                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_CYAN))
                        .show(ui, |ui| {
                            ui.label(
                                egui::RichText::new("◎ Live 实况导出")
                                    .size(11.0)
                                    .strong()
                                    .color(ACCENT_CYAN),
                            );
                        });

                    ui.label(
                        egui::RichText::new(format!(
                            "封面帧 {} · 前 {:.1}s / 后 {:.1}s (共 {:.1}s · {} 帧)",
                            Self::format_timecode(key_f, fps),
                            actual_pre,
                            actual_post,
                            total_sec,
                            total_f
                        ))
                        .monospace()
                        .size(11.0)
                        .color(TEXT_PRIMARY),
                    );

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let running = self.live_job.is_some();
                        ui.add_enabled_ui(!running, |ui| {
                            let is_5s = (self.live_pre_sec - 2.5).abs() < 0.05
                                && (self.live_post_sec - 2.5).abs() < 0.05;
                            let is_2s = (self.live_pre_sec - 1.0).abs() < 0.05
                                && (self.live_post_sec - 1.0).abs() < 0.05;
                            let is_3s = (self.live_pre_sec - 1.5).abs() < 0.05
                                && (self.live_post_sec - 1.5).abs() < 0.05;

                            if pill_button(ui, "加长 5s", is_5s).clicked() {
                                self.live_pre_sec = 2.5;
                                self.live_post_sec = 2.5;
                            }
                            if pill_button(ui, "短实况 2s", is_2s).clicked() {
                                self.live_pre_sec = 1.0;
                                self.live_post_sec = 1.0;
                            }
                            if pill_button(ui, "标准 3s (1.5+1.5)", is_3s).clicked() {
                                self.live_pre_sec = 1.5;
                                self.live_post_sec = 1.5;
                            }
                            ui.label(
                                egui::RichText::new("时长预设:")
                                    .size(11.0)
                                    .color(TEXT_SECONDARY),
                            );
                        });
                    });
                });

                ui.add_space(5.0);

                // Row 2: Progress OR Completed OR Format + Toggles + Export button
                if let Some(job) = &self.live_job {
                    ui.horizontal(|ui| {
                        let stage = job.stage_text();
                        let frac = job.fraction();
                        let txt = format!(
                            "{} ({}/{} 帧 · {:.0}%)",
                            stage,
                            job.done_frames(),
                            job.total_frames(),
                            frac * 100.0
                        );
                        ui.add(
                            egui::ProgressBar::new(frac)
                                .desired_width((ui.available_width() - 80.0).max(160.0))
                                .text(txt)
                                .animate(true),
                        );
                        if pill_button(ui, "中止", false).clicked() {
                            trigger_cancel = true;
                        }
                    });
                } else if let Some(outcome) = self.last_live_outcome.clone() {
                    ui.horizontal_wrapped(|ui| {
                        let pair_note = if outcome.paired_mov.is_some() {
                            " (+ .MOV)"
                        } else {
                            " (单文件)"
                        };
                        let summary = format!(
                            "✓ Live 图已导出：{}{pair_note} · {} 帧 · {:.1}s{}",
                            outcome
                                .primary_jpg
                                .file_name()
                                .map(|n| n.to_string_lossy().to_string())
                                .unwrap_or_default(),
                            outcome.frames,
                            outcome.elapsed_sec,
                            outcome.ai_mode.summary_tag()
                        );
                        ui.label(egui::RichText::new(summary).size(11.5).color(ACCENT_GREEN));

                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if pill_button(ui, "关闭提示", false).clicked() {
                                clear_outcome = true;
                            }
                            if pill_button(ui, "打开输出目录", true).clicked() {
                                open_dir_path = Some(outcome.out_dir.clone());
                            }
                        });
                    });
                } else {
                    ui.horizontal_wrapped(|ui| {
                        ui.label(
                            egui::RichText::new("格式:")
                                .size(11.0)
                                .color(TEXT_SECONDARY),
                        );
                        if pill_button(
                            ui,
                            "iPhone / Mac 实况 (JPG+MOV)",
                            self.live_format == LiveFormat::AppleLivePhoto,
                        )
                        .on_hover_text("写入 Apple ContentIdentifier UUID，导入 iPhone/Mac 照片与小红书自动识别为实况")
                        .clicked()
                        {
                            self.live_format = LiveFormat::AppleLivePhoto;
                        }
                        if pill_button(
                            ui,
                            "安卓动态照片 (单JPG)",
                            self.live_format == LiveFormat::AndroidMotionPhoto,
                        )
                        .on_hover_text("写入标准 GCamera MotionPhoto XMP 并将 MP4 封入 JPG 尾部")
                        .clicked()
                        {
                            self.live_format = LiveFormat::AndroidMotionPhoto;
                        }

                        ui.separator();
                        ui.checkbox(&mut self.live_include_audio, "保留原声");
                        ui.checkbox(&mut self.live_apply_grading, "应用调色/LUT");
                        let ai_ready = self.ai_engine.is_ready();
                        if !ai_ready {
                            self.live_ai_mode = LiveAiDenoiseMode::Off;
                        }
                        ui.separator();
                        ui.label(
                            egui::RichText::new("AI降噪:")
                                .size(11.0)
                                .color(if ai_ready { ACCENT_PURPLE } else { TEXT_MUTED }),
                        );
                        ui.add_enabled_ui(ai_ready, |ui| {
                            for (mode, tip) in [
                                (LiveAiDenoiseMode::Off, "关闭 Live 实况 AI 降噪"),
                                (
                                    LiveAiDenoiseMode::CoverOnly,
                                    "仅对定格主帧 JPG 执行 ONNX AI 降噪（快速）",
                                ),
                                (
                                    LiveAiDenoiseMode::AllFrames,
                                    "对实况全部动态帧及定格封面帧逐帧执行 ONNX AI 降噪（画质最纯净，耗时较长）",
                                ),
                            ] {
                                let active = self.live_ai_mode == mode;
                                let btn = egui::Button::new(
                                    egui::RichText::new(mode.label())
                                        .size(11.0)
                                        .strong()
                                        .color(if active {
                                            BG_CANVAS
                                        } else if ai_ready {
                                            TEXT_PRIMARY
                                        } else {
                                            TEXT_MUTED
                                        }),
                                )
                                .fill(if active {
                                    if mode == LiveAiDenoiseMode::Off {
                                        ACCENT_CYAN
                                    } else {
                                        ACCENT_PURPLE
                                    }
                                } else {
                                    BG_ELEVATED
                                })
                                .stroke(egui::Stroke::new(
                                    1.0_f32,
                                    if active {
                                        if mode == LiveAiDenoiseMode::Off {
                                            ACCENT_CYAN
                                        } else {
                                            ACCENT_PURPLE
                                        }
                                    } else {
                                        BORDER_SUBTLE
                                    },
                                ))
                                .rounding(4.0);
                                if ui
                                    .add(btn)
                                    .on_hover_text(tip)
                                    .on_disabled_hover_text("需就绪 models/*.onnx 及 ONNX Runtime 动态库")
                                    .clicked()
                                {
                                    self.live_ai_mode = mode;
                                }
                            }
                        });

                        ui.separator();
                        for res in [
                            LiveResolution::Original,
                            LiveResolution::Res2K,
                            LiveResolution::Res1080p,
                        ] {
                            if pill_button(ui, res.label(), self.live_resolution == res)
                                .clicked()
                            {
                                self.live_resolution = res;
                            }
                        }

                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if pill_button(ui, "退出", false).clicked() {
                                self.live_mode = false;
                                self.live_previewing = false;
                            }

                            let export_btn = egui::Button::new(
                                egui::RichText::new("◎ 一键导出 Live 图")
                                    .size(11.5)
                                    .strong()
                                    .color(BG_CANVAS),
                            )
                            .fill(ACCENT_CYAN)
                            .rounding(5.0);
                            if ui
                                .add(export_btn)
                                .on_hover_text("直接导出到同级 LivePhotos 文件夹（无需弹窗）")
                                .clicked()
                            {
                                trigger_export = true;
                            }

                            let prev_label = if self.live_previewing && self.playing {
                                "■ 停止试看"
                            } else {
                                "▶ 试看实况"
                            };
                            if pill_button(ui, prev_label, self.live_previewing && self.playing)
                                .on_hover_text("从实况起点播至终点，并在结束后自动定格回封面帧")
                                .clicked()
                            {
                                trigger_preview = true;
                            }
                        });
                    });
                }
            });

        if trigger_cancel {
            self.cancel_live_export();
        }
        if trigger_preview {
            if self.live_previewing && self.playing {
                self.live_previewing = false;
                self.set_playing(false);
                let (_, key, _) = self.live_window_bounds();
                self.seek_to_frame(key);
            } else {
                self.start_live_preview();
            }
        }
        if trigger_export {
            self.start_live_export();
        }
        if let Some(dir) = open_dir_path {
            open_in_file_manager(&dir.to_string_lossy());
        }
        if clear_outcome {
            self.last_live_outcome = None;
        }
    }

}
