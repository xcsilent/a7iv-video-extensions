use crate::app::{ExportFormat, ExportRange, SrawPlayerApp};
use crate::theme::*;
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_adobe_prompt_modal(&mut self, ctx: &egui::Context) {
        let Some(prof) = self.pending_adobe_prompt.clone() else {
            return;
        };
        let mut choice: Option<Option<bool>> = None;
        egui::Window::new("加载 Adobe XMP 预设参数")
            .collapsible(false)
            .resizable(false)
            .anchor(egui::Align2::CENTER_CENTER, egui::vec2(0.0, 0.0))
            .show(ctx, |ui| {
                ui.set_min_width(380.0);
                ui.label(
                    egui::RichText::new(format!("检测到 XMP 预设「{}」包含基础调色参数：", prof.name))
                        .size(12.5)
                        .strong()
                        .color(TEXT_PRIMARY),
                );
                ui.add_space(4.0);
                let b = &prof.basic;
                ui.label(
                    egui::RichText::new(format!(
                        "曝光 {:+.2} EV · 对比 {:+.0} · 高光 {:+.0} · 阴影 {:+.0} · 饱和 {:+.0}",
                        b.exposure,
                        b.contrast * 100.0,
                        b.highlights * 100.0,
                        b.shadows * 100.0,
                        b.saturation * 100.0
                    ))
                    .monospace()
                    .size(11.0)
                    .color(ACCENT_PURPLE),
                );
                ui.add_space(6.0);
                ui.label(
                    egui::RichText::new(
                        "请选择如何应用这些基础参数（曲线 / HSL / 内嵌 3D 表将始终在 GPU 渲染）：",
                    )
                    .size(11.5)
                    .color(TEXT_SECONDARY),
                );
                ui.add_space(10.0);
                ui.horizontal(|ui| {
                    if ui
                        .add(
                            egui::Button::new(
                                egui::RichText::new("填入右侧滑块（可继续微调）")
                                    .size(11.5)
                                    .strong()
                                    .color(BG_CANVAS),
                            )
                            .fill(ACCENT_PURPLE)
                            .rounding(5.0),
                        )
                        .clicked()
                    {
                        choice = Some(Some(true));
                    }
                    if pill_button(ui, "保持滑块归零（叠加模式）", false).clicked() {
                        choice = Some(Some(false));
                    }
                    if pill_button(ui, "取消", false).clicked() {
                        choice = Some(None);
                    }
                });
            });

        if let Some(c) = choice {
            self.pending_adobe_prompt = None;
            if let Some(load_sliders) = c {
                self.commit_adobe_profile(prof, load_sliders);
            }
        }
    }


    pub(crate) fn draw_export_modal(&mut self, ctx: &egui::Context) {
        let modal_exporting = self
            .export_job
            .as_ref()
            .is_some_and(|j| !j.is_snapshot || self.show_export_window);
        if !self.show_export_window && !modal_exporting {
            return;
        }
        let mut open = self.show_export_window || modal_exporting;
        let exporting = self.export_job.is_some();

        egui::Window::new("批量导出 (16-bit PNG / ProRes / H.265)")
            .open(&mut open)
            .collapsible(false)
            .resizable(false)
            .anchor(egui::Align2::CENTER_CENTER, egui::vec2(0.0, 0.0))
            .fixed_size(egui::vec2(440.0, 245.0))
            .show(ctx, |ui| {
                ui.add_enabled_ui(!exporting, |ui| {
                    ui.horizontal(|ui| {
                        ui.label(
                            egui::RichText::new("导出范围")
                                .size(12.0)
                                .color(TEXT_SECONDARY),
                        );
                        ui.selectable_value(
                            &mut self.export_range,
                            ExportRange::CurrentFrame,
                            "当前帧",
                        );
                        ui.selectable_value(
                            &mut self.export_range,
                            ExportRange::InOutRange,
                            "出入点区间 (I-O)",
                        );
                        ui.selectable_value(
                            &mut self.export_range,
                            ExportRange::FullClip,
                            "全片",
                        );
                    });
                    ui.add_space(6.0);
                    ui.horizontal(|ui| {
                        ui.label(
                            egui::RichText::new("输出格式")
                                .size(12.0)
                                .color(TEXT_SECONDARY),
                        );
                        egui::ComboBox::from_id_salt("export_fmt_combo")
                            .width(290.0)
                            .selected_text(self.export_format.label())
                            .show_ui(ui, |ui| {
                                for f in [
                                    ExportFormat::Png16Sequence,
                                    ExportFormat::ProRes422Hq,
                                    ExportFormat::H265TenBit,
                                ] {
                                    ui.selectable_value(&mut self.export_format, f, f.label());
                                }
                            });
                    });
                    ui.add_space(6.0);
                    let ai_ready = self.ai_engine.is_ready();
                    if !ai_ready {
                        self.export_use_ai = false;
                    }
                    ui.add_enabled_ui(ai_ready, |ui| {
                        ui.checkbox(
                            &mut self.export_use_ai,
                            egui::RichText::new(if ai_ready {
                                format!(
                                    "导出时启用 ONNX AI 降噪 ({}, 可与 C 时域联合)",
                                    self.ai_engine.model_name
                                )
                            } else {
                                "导出时启用 ONNX AI 降噪 (需就绪 models/*.onnx)".to_string()
                            })
                            .size(11.5)
                            .color(if ai_ready { ACCENT_PURPLE } else { TEXT_MUTED }),
                        );
                    });
                    ui.add_space(4.0);
                    let audio_hint = if self.audio.is_some() {
                        "视频格式将自动混入配对 .WAV 音轨，且自动去除伪彩/斑马纹/遮罩等监看叠加层。"
                    } else {
                        "将按当前调色与 16-bit 3D LUT 渲染输出，自动去除监看叠加层。"
                    };
                    ui.label(egui::RichText::new(audio_hint).size(11.0).color(TEXT_MUTED));
                });

                ui.add_space(10.0);
                if let Some(job) = &self.export_job {
                    let total = job.total_frames().max(1);
                    let done = job.done_frames();
                    let frac = job.fraction();
                    let stage = job.stage_text();
                    let elapsed = job.started_at.elapsed().as_secs_f32();
                    let eta_txt = if frac > 0.02 && frac < 0.995 {
                        let rem = elapsed * ((1.0 - frac) / frac);
                        format!(" · 剩余约 {:.0}s", rem)
                    } else {
                        format!(" · 已用 {:.1}s", elapsed)
                    };
                    ui.label(
                        egui::RichText::new(stage)
                            .size(11.5)
                            .color(ACCENT_CYAN),
                    );
                    ui.add_space(4.0);
                    ui.add(
                        egui::ProgressBar::new(frac)
                            .text(format!(
                                "{}/{} 帧 ({:.0}%){}",
                                done,
                                total,
                                frac * 100.0,
                                eta_txt
                            ))
                            .animate(true),
                    );
                    ui.add_space(8.0);
                    if pill_button(ui, "取消导出", true).clicked() {
                        self.cancel_export();
                    }
                } else {
                    ui.horizontal(|ui| {
                        if pill_button(ui, "开始导出...", true).clicked() {
                            self.start_export();
                        }
                        if pill_button(ui, "仅导出当前帧 16-bit PNG", false).clicked() {
                            self.save_snapshot();
                        }
                    });
                }
            });

        if !exporting {
            self.show_export_window = open;
        }
    }

}
