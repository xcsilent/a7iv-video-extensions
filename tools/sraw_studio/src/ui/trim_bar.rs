use std::path::PathBuf;
use crate::app::SrawPlayerApp;
use crate::theme::*;
use crate::trim::{estimate_trim, format_bytes_human, move_to_trash, TrimSaveMode};
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_trim_bar(&mut self, ui: &mut egui::Ui) {
        if !self.trim_mode && self.trim_job.is_none() && self.last_trim_outcome.is_none() {
            return;
        }
        let Some(meta) = self.meta.as_ref() else {
            return;
        };
        let (in_f, out_f) = self.active_bounds();
        let est = estimate_trim(meta, &self.frame_entries, in_f, out_f);

        let mut trigger_trim = false;
        let mut trigger_cancel = false;
        let mut open_new_path: Option<PathBuf> = None;
        let mut trash_sources: Option<(PathBuf, Option<PathBuf>)> = None;
        let mut clear_outcome = false;

        egui::Frame::none()
            .fill(BG_CARD)
            .rounding(6.0)
            .inner_margin(egui::Margin::symmetric(10.0, 7.0))
            .stroke(egui::Stroke::new(
                1.0_f32,
                egui::Color32::from_rgba_unmultiplied(245, 176, 65, 110),
            ))
            .show(ui, |ui| {
                // Row 1: Trim badge + live space savings + save mode pills
                ui.horizontal_wrapped(|ui| {
                    egui::Frame::none()
                        .fill(egui::Color32::from_rgba_unmultiplied(245, 176, 65, 34))
                        .rounding(4.0)
                        .inner_margin(egui::Margin::symmetric(6.0, 2.0))
                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_AMBER))
                        .show(ui, |ui| {
                            ui.label(
                                egui::RichText::new("无损裁切")
                                    .size(11.0)
                                    .strong()
                                    .color(ACCENT_AMBER),
                            );
                        });

                    ui.label(
                        egui::RichText::new(format!(
                            "区间 {} ~ {} · 保留 {:.2}s ({}/{} 帧) · 约 {} · ",
                            Self::format_timecode(est.in_frame, meta.fps()),
                            Self::format_timecode(est.out_frame, meta.fps()),
                            est.keep_duration_sec,
                            est.keep_frames,
                            est.total_frames,
                            format_bytes_human(est.est_out_bytes),
                        ))
                        .monospace()
                        .size(11.0)
                        .color(TEXT_PRIMARY),
                    );
                    ui.label(
                        egui::RichText::new(format!(
                            "节省 {} ({:.0}%)",
                            format_bytes_human(est.saved_bytes),
                            est.saved_pct
                        ))
                        .monospace()
                        .size(11.0)
                        .strong()
                        .color(if est.saved_bytes > 0 {
                            ACCENT_GREEN
                        } else {
                            TEXT_MUTED
                        }),
                    );

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let running = self.trim_job.is_some();
                        ui.add_enabled_ui(!running, |ui| {
                            if pill_button(
                                ui,
                                "覆盖原文件",
                                self.trim_save_mode == TrimSaveMode::OverwriteInPlace,
                            )
                            .on_hover_text("直接覆盖原文件；仅裁尾部时毫秒级截断且零额外空间")
                            .clicked()
                            {
                                self.trim_save_mode = TrimSaveMode::OverwriteInPlace;
                                self.trim_confirm_overwrite = false;
                            }
                            if pill_button(
                                ui,
                                "另存为新剪辑",
                                self.trim_save_mode == TrimSaveMode::SaveAsNew,
                            )
                            .on_hover_text("生成 _trim.SRAW（与同步 .WAV），原文件绝对安全")
                            .clicked()
                            {
                                self.trim_save_mode = TrimSaveMode::SaveAsNew;
                                self.trim_confirm_overwrite = false;
                            }
                        });

                        if self.trim_save_mode == TrimSaveMode::OverwriteInPlace && est.is_tail_only
                        {
                            egui::Frame::none()
                                .fill(ACCENT_GREEN_DIM)
                                .rounding(4.0)
                                .inner_margin(egui::Margin::symmetric(6.0, 2.0))
                                .stroke(egui::Stroke::new(1.0_f32, ACCENT_GREEN))
                                .show(ui, |ui| {
                                    ui.label(
                                        egui::RichText::new("仅裁尾 · 瞬时零空间")
                                            .size(10.5)
                                            .strong()
                                            .color(ACCENT_GREEN),
                                    );
                                });
                        }
                    });
                });

                ui.add_space(5.0);

                // Row 2: Progress / Post-outcome / Action buttons
                if let Some(job) = &self.trim_job {
                    let prog = job.progress.lock().clone();
                    ui.horizontal(|ui| {
                        let txt = if prog.speed_mbps > 1.0 {
                            format!(
                                "{} · {:.0}% ({:.0} MB/s)",
                                prog.stage,
                                prog.fraction() * 100.0,
                                prog.speed_mbps
                            )
                        } else {
                            format!("{} · {:.0}%", prog.stage, prog.fraction() * 100.0)
                        };
                        ui.add(
                            egui::ProgressBar::new(prog.fraction())
                                .desired_width((ui.available_width() - 80.0).max(160.0))
                                .text(txt),
                        );
                        if pill_button(ui, "中止", false).clicked() {
                            trigger_cancel = true;
                        }
                    });
                } else if let Some(outcome) = self.last_trim_outcome.clone() {
                    ui.horizontal_wrapped(|ui| {
                        let summary = format!(
                            "✓ 裁切完成：{} ({} 帧 · {} · 节省 {} · {:.2}s)",
                            outcome
                                .output_sraw
                                .file_name()
                                .map(|n| n.to_string_lossy().to_string())
                                .unwrap_or_default(),
                            outcome.kept_frames,
                            format_bytes_human(outcome.out_bytes),
                            format_bytes_human(outcome.saved_bytes),
                            outcome.elapsed_sec
                        );
                        ui.label(egui::RichText::new(summary).size(11.5).color(ACCENT_GREEN));

                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if pill_button(ui, "关闭提示", false).clicked() {
                                clear_outcome = true;
                            }
                            if outcome.mode == TrimSaveMode::SaveAsNew
                                && outcome.source_sraw.exists()
                            {
                                if self.trim_confirm_trash {
                                    if pill_button(ui, "取消", false).clicked() {
                                        self.trim_confirm_trash = false;
                                    }
                                    if ui
                                        .add(
                                            egui::Button::new(
                                                egui::RichText::new("确认移入回收站")
                                                    .size(11.5)
                                                    .strong()
                                                    .color(BG_CANVAS),
                                            )
                                            .fill(ACCENT_RED)
                                            .rounding(5.0),
                                        )
                                        .clicked()
                                    {
                                        trash_sources = Some((
                                            outcome.source_sraw.clone(),
                                            outcome.source_wav.clone(),
                                        ));
                                    }
                                } else if pill_button(ui, "原文件移至回收站", false)
                                    .on_hover_text("将原始 .SRAW（及伴随 .WAV）移入系统回收站释放空间")
                                    .clicked()
                                {
                                    self.trim_confirm_trash = true;
                                }
                                if pill_button(ui, "打开新剪辑", true).clicked() {
                                    open_new_path = Some(outcome.output_sraw.clone());
                                }
                            }
                        });
                    });
                } else {
                    ui.horizontal_wrapped(|ui| {
                        ui.label(
                            egui::RichText::new("拖动时间轴两端琥珀色手柄（或按 I / O）设定裁切头尾")
                                .size(11.0)
                                .color(TEXT_SECONDARY),
                        );

                        if self.trim_save_mode == TrimSaveMode::OverwriteInPlace && !est.is_tail_only
                        {
                            ui.add_space(6.0);
                            ui.checkbox(&mut self.trim_allow_inplace_shift, "低空间原位前移")
                                .on_hover_text(
                                    "勾选后直接在原文件内前移搬运（无需额外磁盘空间），但中途断电存在损坏风险",
                                );
                        }

                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if pill_button(ui, "退出裁切", false).clicked() {
                                self.trim_mode = false;
                                self.trim_confirm_overwrite = false;
                            }

                            if self.trim_confirm_overwrite {
                                if pill_button(ui, "取消", false).clicked() {
                                    self.trim_confirm_overwrite = false;
                                }
                                let confirm_txt = if est.is_tail_only {
                                    "确认极速截断原文件"
                                } else {
                                    "确认覆盖原文件"
                                };
                                if ui
                                    .add(
                                        egui::Button::new(
                                            egui::RichText::new(confirm_txt)
                                                .size(11.5)
                                                .strong()
                                                .color(BG_CANVAS),
                                        )
                                        .fill(ACCENT_RED)
                                        .rounding(5.0),
                                    )
                                    .clicked()
                                {
                                    trigger_trim = true;
                                }
                            } else {
                                let btn_label = match self.trim_save_mode {
                                    TrimSaveMode::SaveAsNew => "另存为新剪辑",
                                    TrimSaveMode::OverwriteInPlace => {
                                        if est.is_tail_only {
                                            "极速裁尾覆盖"
                                        } else {
                                            "执行覆盖裁切"
                                        }
                                    }
                                };
                                ui.add_enabled_ui(!est.is_no_op, |ui| {
                                    let btn = egui::Button::new(
                                        egui::RichText::new(btn_label)
                                            .size(11.5)
                                            .strong()
                                            .color(BG_CANVAS),
                                    )
                                    .fill(if est.is_no_op {
                                        egui::Color32::from_rgb(70, 74, 84)
                                    } else {
                                        ACCENT_AMBER
                                    })
                                    .rounding(5.0);
                                    if ui
                                        .add(btn)
                                        .on_hover_text(if est.is_no_op {
                                            "请先拖动头部或尾部手柄缩小区间"
                                        } else {
                                            "无损裁切 SRAW 与同步 WAV 音轨"
                                        })
                                        .clicked()
                                    {
                                        if self.trim_save_mode == TrimSaveMode::OverwriteInPlace {
                                            self.trim_confirm_overwrite = true;
                                        } else {
                                            trigger_trim = true;
                                        }
                                    }
                                });
                            }

                            if pill_button(ui, "重置区间", false).clicked() {
                                self.in_point = Some(0);
                                self.out_point = Some(self.total_frames.saturating_sub(1));
                                self.trim_confirm_overwrite = false;
                            }
                        });
                    });
                }
            });

        if trigger_cancel {
            if let Some(j) = &self.trim_job {
                j.cancel();
            }
        }
        if trigger_trim {
            self.start_trim();
        }
        if let Some(p) = open_new_path {
            // Save original clip's sidecar BEFORE clearing trim UI state
            self.save_current_sidecar();
            self.last_trim_outcome = None;
            self.trim_mode = false;
            self.open_sraw(&p);
        }
        if let Some((src_sraw, src_wav)) = trash_sources {
            let new_sraw = self
                .last_trim_outcome
                .as_ref()
                .map(|o| o.output_sraw.clone());
            let was_current = self.meta.as_ref().map(|m| &m.path) == Some(&src_sraw);
            // Release file handles & unmount VFS on the same dir before trashing original
            if was_current {
                self.reader = None;
                self.audio = None;
            }
            if self.vfs_mount.is_mounted() {
                let same_dir = src_sraw
                    .parent()
                    .map(|p| self.vfs_mount.src_dir.as_deref() == Some(p))
                    .unwrap_or(false);
                if same_dir {
                    let _ = self.vfs_mount.unmount();
                }
            }
            match move_to_trash(&src_sraw) {
                Ok(()) => {
                    if let Some(sw) = src_wav {
                        let _ = move_to_trash(&sw);
                    }
                    // Also remove original sidecar if present and prevent open_sraw from re-creating it!
                    let _ = move_to_trash(&crate::sidecar::sidecar_path_for(&src_sraw));
                    if was_current {
                        self.meta = None;
                    }
                    self.last_trim_outcome = None;
                    self.trim_confirm_trash = false;
                    self.trim_mode = false;
                    self.set_status("原文件已移至回收站并释放空间".to_string(), false);
                    if let Some(np) = new_sraw {
                        self.open_sraw(&np);
                    }
                }
                Err(e) => {
                    self.set_status(format!("移入回收站失败: {}", e), true);
                    if was_current {
                        self.open_sraw(&src_sraw);
                    }
                }
            }
        }
        if clear_outcome {
            self.last_trim_outcome = None;
            self.trim_confirm_trash = false;
        }
    }

}
