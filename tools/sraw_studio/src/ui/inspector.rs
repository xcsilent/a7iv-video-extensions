use crate::app::{ColorPipelineMode, CubeInputSpace, SrawPlayerApp};
use crate::gpu::{AspectMask, ColorMode, DenoiseMode, ScopeMode};
use crate::theme::*;
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_right_inspector_panel(&mut self, ctx: &egui::Context) {
        if self.show_inspector {
            egui::SidePanel::right("inspector_panel")
                .default_width(322.0)
                .min_width(284.0)
                .max_width(430.0)
                .resizable(true)
                .frame(
                    egui::Frame::none()
                        .fill(BG_PANEL)
                        .inner_margin(egui::Margin::symmetric(10.0, 10.0))
                        .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE)),
                )
                .show(ctx, |ui| {
                    egui::ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            // 0. Per-Frame Shooting Metadata (EXIF / P1) Card
                            if let Some(ref meta) = self.meta {
                                studio_card(ui, "当前帧拍摄参数 (EXIF)", |ui| {
                                    if let Some(ref fm) = self.current_frame_meta {
                                        if fm.has_exposure_data() {
                                            ui.horizontal_wrapped(|ui| {
                                                let chips: [(&str, Option<String>, egui::Color32); 3] = [
                                                    ("光圈", fm.format_aperture(), ACCENT_AMBER),
                                                    ("快门", fm.format_shutter(), ACCENT_CYAN),
                                                    ("感光度", fm.format_iso(), ACCENT_GREEN),
                                                ];
                                                for (_lbl, val_opt, col) in chips {
                                                    let txt = val_opt.unwrap_or_else(|| "--".to_string());
                                                    egui::Frame::none()
                                                        .fill(BG_ELEVATED)
                                                        .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE))
                                                        .rounding(4.0)
                                                        .inner_margin(egui::Margin::symmetric(7.0, 3.0))
                                                        .show(ui, |ui| {
                                                            ui.label(
                                                                egui::RichText::new(txt)
                                                                    .monospace()
                                                                    .strong()
                                                                    .size(11.5)
                                                                    .color(col),
                                                            );
                                                        });
                                                }
                                            });
                                            ui.add_space(4.0);
                                            egui::Grid::new("frame_exif_grid")
                                                .num_columns(2)
                                                .spacing([10.0, 2.5])
                                                .show(ui, |ui| {
                                                    let rows: [(&str, String); 4] = [
                                                        (
                                                            "焦距 / 补偿",
                                                            format!(
                                                                "{}  ·  {}",
                                                                fm.format_focal().unwrap_or_else(|| "--".into()),
                                                                fm.format_ev().unwrap_or_else(|| "--".into())
                                                            ),
                                                        ),
                                                        (
                                                            "相机白平衡",
                                                            fm.format_wb().unwrap_or_else(|| "--".into()),
                                                        ),
                                                        (
                                                            "镜头型号",
                                                            if fm.lens_model.is_empty() {
                                                                "未记录".to_string()
                                                            } else {
                                                                fm.lens_model.clone()
                                                            },
                                                        ),
                                                        (
                                                            "帧与陀螺仪",
                                                            format!(
                                                                "#{} ({:.3}s) · {}",
                                                                fm.seq,
                                                                fm.ts_ns as f64 / 1e9,
                                                                if fm.gyro_slots > 0 || fm.gyro_bytes > 0 {
                                                                    format!(
                                                                        "IMU {}Hz ({} slots)",
                                                                        meta.gyro_calib.hz, fm.gyro_slots
                                                                    )
                                                                } else if meta.gyro_calib.samples_total > 0 {
                                                                    format!("IMU {}Hz", meta.gyro_calib.hz)
                                                                } else {
                                                                    "无陀螺仪".to_string()
                                                                }
                                                            ),
                                                        ),
                                                    ];
                                                    for (k, v) in rows {
                                                        ui.label(
                                                            egui::RichText::new(k)
                                                                .size(10.5)
                                                                .color(TEXT_MUTED),
                                                        );
                                                        ui.label(
                                                            egui::RichText::new(v)
                                                                .size(10.8)
                                                                .color(TEXT_PRIMARY),
                                                        );
                                                        ui.end_row();
                                                    }
                                                });
                                            if !meta.datetime_str.is_empty() {
                                                ui.add_space(2.0);
                                                ui.label(
                                                    egui::RichText::new(format!(
                                                        "拍摄时间: {}  ·  {}",
                                                        meta.datetime_str,
                                                        if fm.from_frame_p1 {
                                                            "逐帧实测 P1"
                                                        } else {
                                                            "片段头 P1"
                                                        }
                                                    ))
                                                    .size(10.0)
                                                    .color(TEXT_MUTED),
                                                );
                                            }
                                        } else {
                                            ui.label(
                                                egui::RichText::new(format!(
                                                    "帧 #{} ({:.3}s) · 该素材未记录 P1 拍摄参数",
                                                    fm.seq,
                                                    fm.ts_ns as f64 / 1e9
                                                ))
                                                .size(10.5)
                                                .color(TEXT_MUTED),
                                            );
                                        }
                                    }
                                });
                                ui.add_space(8.0);
                            }

                            // 1. Color Pipeline & Lens/Sensor Correction Card
                            studio_card(ui, "色彩管理与传感器校正", |ui| {
                                // 3-way mutually exclusive Color Pipeline Mode selector
                                ui.horizontal(|ui| {
                                    let prev_mode = self.pipeline_mode;
                                    let btn_709 = egui::Button::new(
                                        egui::RichText::new("内置 709")
                                            .size(11.0)
                                            .strong()
                                            .color(if self.pipeline_mode == ColorPipelineMode::Builtin {
                                                BG_CANVAS
                                            } else {
                                                TEXT_SECONDARY
                                            }),
                                    )
                                    .fill(if self.pipeline_mode == ColorPipelineMode::Builtin {
                                        ACCENT_AMBER
                                    } else {
                                        BG_ELEVATED
                                    })
                                    .rounding(4.0);
                                    if ui
                                        .add(btn_709)
                                        .on_hover_text("索尼内置 RAW -> Rec.709 / sRGB / S-Log3（互斥，自动旁路 LUT 与 Adobe）")
                                        .clicked()
                                    {
                                        self.pipeline_mode = ColorPipelineMode::Builtin;
                                    }

                                    let btn_lut = egui::Button::new(
                                        egui::RichText::new("3D LUT")
                                            .size(11.0)
                                            .strong()
                                            .color(if self.pipeline_mode == ColorPipelineMode::CubeLut {
                                                BG_CANVAS
                                            } else {
                                                TEXT_SECONDARY
                                            }),
                                    )
                                    .fill(if self.pipeline_mode == ColorPipelineMode::CubeLut {
                                        ACCENT_CYAN
                                    } else {
                                        BG_ELEVATED
                                    })
                                    .rounding(4.0);
                                    if ui
                                        .add(btn_lut)
                                        .on_hover_text("外部 .cube 3D LUT 管线（互斥，自动旁路内置 709 与 Adobe）")
                                        .clicked()
                                    {
                                        self.pipeline_mode = ColorPipelineMode::CubeLut;
                                    }

                                    let btn_adobe = egui::Button::new(
                                        egui::RichText::new("Adobe XMP/DCP")
                                            .size(11.0)
                                            .strong()
                                            .color(if self.pipeline_mode == ColorPipelineMode::AdobeProfile {
                                                BG_CANVAS
                                            } else {
                                                TEXT_SECONDARY
                                            }),
                                    )
                                    .fill(if self.pipeline_mode == ColorPipelineMode::AdobeProfile {
                                        ACCENT_PURPLE
                                    } else {
                                        BG_ELEVATED
                                    })
                                    .rounding(4.0);
                                    if ui
                                        .add(btn_adobe)
                                        .on_hover_text("加载 Adobe .xmp / .xml / .dcp 相机配置文件（互斥，自动旁路 709 与 LUT）")
                                        .clicked()
                                    {
                                        self.pipeline_mode = ColorPipelineMode::AdobeProfile;
                                    }

                                    if self.pipeline_mode != prev_mode {
                                        self.apply_active_color_pipeline();
                                    }
                                });

                                ui.add_space(4.0);

                                match self.pipeline_mode {
                                    ColorPipelineMode::Builtin => {
                                        ui.horizontal(|ui| {
                                            ui.label(
                                                egui::RichText::new("色彩空间")
                                                    .size(11.5)
                                                    .color(TEXT_SECONDARY),
                                            );
                                            let prev = self.builtin_color_mode;
                                            egui::ComboBox::from_id_salt("color_mode_combo")
                                                .width(ui.available_width())
                                                .selected_text(self.builtin_color_mode.label())
                                                .show_ui(ui, |ui| {
                                                    for mode in [
                                                        ColorMode::Rec709Filmic,
                                                        ColorMode::Rec709Standard,
                                                        ColorMode::DisplaySrgb,
                                                        ColorMode::SLog3,
                                                        ColorMode::SLog3SGamut3,
                                                    ] {
                                                        ui.selectable_value(
                                                            &mut self.builtin_color_mode,
                                                            mode,
                                                            mode.label(),
                                                        );
                                                    }
                                                });
                                            if self.builtin_color_mode != prev {
                                                self.apply_active_color_pipeline();
                                            }
                                        });
                                    }
                                    ColorPipelineMode::CubeLut => {
                                        ui.horizontal(|ui| {
                                            let lname = self
                                                .cube_lut
                                                .as_ref()
                                                .map(|l| format!("{} ({}³)", l.name, l.size))
                                                .unwrap_or_else(|| "未加载 .cube 文件".into());
                                            ui.label(
                                                egui::RichText::new(lname)
                                                    .size(11.0)
                                                    .color(ACCENT_CYAN),
                                            );
                                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                                if pill_button(ui, "加载 .cube", false).clicked() {
                                                    if let Some(p) = rfd::FileDialog::new()
                                                        .add_filter("3D LUT", &["cube", "CUBE"])
                                                        .pick_file()
                                                    {
                                                        self.open_lut(&p);
                                                    }
                                                }
                                            });
                                        });
                                        ui.horizontal_wrapped(|ui| {
                                            ui.label(egui::RichText::new("输入空间").size(11.0).color(TEXT_SECONDARY));
                                            let prev_sp = self.cube_input_space;
                                            for sp in [
                                                CubeInputSpace::SLog3,
                                                CubeInputSpace::SLog3SGamut3,
                                                CubeInputSpace::LinearRaw,
                                                CubeInputSpace::Rec709,
                                            ] {
                                                if pill_button(ui, sp.label(), self.cube_input_space == sp).clicked() {
                                                    self.cube_input_space = sp;
                                                }
                                            }
                                            if self.cube_input_space != prev_sp {
                                                self.apply_active_color_pipeline();
                                            }
                                        });
                                        let prev_st = self.cube_lut_strength;
                                        pro_slider(
                                            ui,
                                            "LUT 强度",
                                            &mut self.cube_lut_strength,
                                            0.0..=1.0,
                                            1.0,
                                            "",
                                            self.cube_lut.is_some(),
                                        );
                                        if (self.cube_lut_strength - prev_st).abs() > 1e-4 {
                                            self.apply_active_color_pipeline();
                                        }
                                    }
                                    ColorPipelineMode::AdobeProfile => {
                                        ui.horizontal(|ui| {
                                            let pname = self
                                                .adobe_profile
                                                .as_ref()
                                                .map(|p| p.name.clone())
                                                .unwrap_or_else(|| "未加载 XMP/XML/DCP".into());
                                            ui.label(
                                                egui::RichText::new(pname)
                                                    .size(11.0)
                                                    .strong()
                                                    .color(ACCENT_PURPLE),
                                            );
                                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                                if pill_button(ui, "加载 XMP/DCP", false).clicked() {
                                                    if let Some(p) = rfd::FileDialog::new()
                                                        .add_filter("Adobe Profile", &["xmp", "XMP", "xml", "XML", "dcp", "DCP"])
                                                        .pick_file()
                                                    {
                                                        self.open_adobe_profile(&p);
                                                    }
                                                }
                                            });
                                        });
                                        if let Some(ref prof) = self.adobe_profile {
                                            ui.horizontal_wrapped(|ui| {
                                                for b in &prof.summary_badges {
                                                    egui::Frame::none()
                                                        .fill(ACCENT_PURPLE_DIM)
                                                        .rounding(3.0)
                                                        .inner_margin(egui::Margin::symmetric(5.0, 1.0))
                                                        .show(ui, |ui| {
                                                            ui.label(
                                                                egui::RichText::new(b)
                                                                    .size(10.0)
                                                                    .color(ACCENT_PURPLE),
                                                            );
                                                        });
                                                }
                                            });
                                        }
                                        let prev_st = self.adobe_strength;
                                        pro_slider(
                                            ui,
                                            "配置文件强度",
                                            &mut self.adobe_strength,
                                            0.0..=1.0,
                                            1.0,
                                            "",
                                            self.adobe_baked_lut.is_some(),
                                        );
                                        if (self.adobe_strength - prev_st).abs() > 1e-4 {
                                            self.apply_active_color_pipeline();
                                        }
                                    }
                                }
                                ui.add_space(3.0);
                                ui.horizontal(|ui| {
                                    ui.label(
                                        egui::RichText::new("画幅遮罩")
                                            .size(11.5)
                                            .color(TEXT_SECONDARY),
                                    );
                                    egui::ComboBox::from_id_salt("aspect_mask_combo")
                                        .width(ui.available_width())
                                        .selected_text(self.params.aspect_mask.label())
                                        .show_ui(ui, |ui| {
                                            for m in [
                                                AspectMask::Off,
                                                AspectMask::Ratio239,
                                                AspectMask::Ratio185,
                                                AspectMask::Ratio43,
                                                AspectMask::Ratio916,
                                                AspectMask::ActionSafe90,
                                            ] {
                                                ui.selectable_value(
                                                    &mut self.params.aspect_mask,
                                                    m,
                                                    m.label(),
                                                );
                                            }
                                        });
                                });
                                ui.add_space(3.0);
                                ui.checkbox(
                                    &mut self.params.full_res_demosaic,
                                    egui::RichText::new("边缘自适应全分辨率去马赛克").size(11.5),
                                );
                                if matches!(
                                    self.params.color_mode,
                                    ColorMode::Rec709Standard | ColorMode::DisplaySrgb
                                ) {
                                    ui.checkbox(
                                        &mut self.params.soft_rolloff,
                                        egui::RichText::new("柔和滚降 (Soft Rolloff)").size(11.5),
                                    );
                                }
                                pro_slider(
                                    ui,
                                    "坏点/热噪剔除 (Hot Pixel)",
                                    &mut self.params.hot_pixel_thresh,
                                    0.0..=0.40,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "镜头暗角补偿 (Vignette)",
                                    &mut self.params.vignette,
                                    -0.5..=1.2,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "对焦峰值灵敏度 (Peaking)",
                                    &mut self.params.focus_peaking,
                                    0.0..=1.0,
                                    0.0,
                                    "",
                                    true,
                                );
                            });

                            ui.add_space(8.0);

                            // 2. Primary Color Grading Card
                            studio_card(ui, "一级调色 (Primary Grading)", |ui| {
                                ui.horizontal_wrapped(|ui| {
                                    if pill_button(ui, "自动曝光", false).clicked() {
                                        self.auto_exposure_current();
                                    }
                                    if pill_button(ui, "吸管WB", self.wb_picker_active)
                                        .clicked()
                                    {
                                        self.wb_picker_active = !self.wb_picker_active;
                                    }
                                    if pill_button(ui, "自然709", false).clicked() {
                                        self.pipeline_mode = ColorPipelineMode::Builtin;
                                        self.builtin_color_mode = ColorMode::Rec709Filmic;
                                        self.params.contrast = 0.05;
                                        self.params.highlights = -0.10;
                                        self.params.shadows = 0.05;
                                        self.params.saturation = 1.05;
                                        self.params.temp = 0.0;
                                        self.params.tint = 0.0;
                                        self.apply_active_color_pipeline();
                                    }
                                    if pill_button(ui, "电影暖调", false).clicked() {
                                        self.pipeline_mode = ColorPipelineMode::Builtin;
                                        self.builtin_color_mode = ColorMode::Rec709Filmic;
                                        self.params.contrast = 0.18;
                                        self.params.highlights = -0.22;
                                        self.params.shadows = 0.12;
                                        self.params.temp = 0.18;
                                        self.params.tint = -0.04;
                                        self.params.saturation = 1.10;
                                        self.apply_active_color_pipeline();
                                    }
                                    if pill_button(ui, "保存记忆", false)
                                        .on_hover_text("立即保存当前素材 .sraw.json 调色侧车文件")
                                        .clicked()
                                    {
                                        self.save_current_sidecar();
                                        self.set_status("已保存当前素材调色记忆 (.json)", false);
                                    }
                                    if pill_button(ui, "重置", false).clicked() {
                                        // Only reset primary grading controls; preserve pipeline, denoise, sensor & overlay settings.
                                        self.params.exposure = 0.0;
                                        self.params.contrast = 0.0;
                                        self.params.highlights = 0.0;
                                        self.params.shadows = 0.0;
                                        self.params.local_tone_strength = 0.65;
                                        self.params.highlight_recovery = true;
                                        self.params.temp = 0.0;
                                        self.params.tint = 0.0;
                                        self.params.saturation = 1.0;
                                        self.clear_ai_preview();
                                    }
                                });
                                ui.add_space(4.0);

                                pro_slider(
                                    ui,
                                    "曝光 (Exposure)",
                                    &mut self.params.exposure,
                                    -4.0..=6.0,
                                    0.0,
                                    " EV",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "对比度 (Contrast)",
                                    &mut self.params.contrast,
                                    -1.0..=1.0,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "高光 (Highlights)",
                                    &mut self.params.highlights,
                                    -1.0..=1.0,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "阴影 (Shadows)",
                                    &mut self.params.shadows,
                                    -1.0..=1.0,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "局部色调 (Local Tone)",
                                    &mut self.params.local_tone_strength,
                                    0.0..=1.0,
                                    0.65,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "色温 (Temp)",
                                    &mut self.params.temp,
                                    -2.0..=2.0,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "色调 (Tint)",
                                    &mut self.params.tint,
                                    -2.0..=2.0,
                                    0.0,
                                    "",
                                    true,
                                );
                                pro_slider(
                                    ui,
                                    "饱和度 (Saturation)",
                                    &mut self.params.saturation,
                                    0.0..=2.0,
                                    1.0,
                                    "",
                                    true,
                                );
                                ui.add_space(2.0);
                                ui.checkbox(
                                    &mut self.params.highlight_recovery,
                                    egui::RichText::new("高光削波重建 (Highlight Recovery)")
                                        .size(11.0)
                                        .color(TEXT_SECONDARY),
                                )
                                .on_hover_text("在传感器 RAW 域平滑重建单通道饱和高光，避免拉低高光时出现品红/死灰块");
                            });

                            ui.add_space(8.0);

                            // 3. Hybrid Denoise Card: Multi-Frame Temporal + Local ONNX AI
                            studio_card(ui, "时域 + AI 混合降噪", |ui| {
                                ui.horizontal_wrapped(|ui| {
                                    ui.spacing_mut().item_spacing.x = 3.0;
                                    let modes = [
                                        (DenoiseMode::Off, "关"),
                                        (DenoiseMode::Spatial, "空间"),
                                        (DenoiseMode::Temporal, "时域"),
                                        (DenoiseMode::Ai, "AI"),
                                        (DenoiseMode::Hybrid, "联合"),
                                    ];
                                    for (m, lbl) in modes {
                                        if pill_button(ui, lbl, self.params.denoise_mode == m)
                                            .clicked()
                                        {
                                            self.set_denoise_mode(m);
                                        }
                                    }
                                });
                                ui.add_space(4.0);

                                let mode = self.params.denoise_mode;
                                if mode.uses_gpu_nr() {
                                    pro_slider(
                                        ui,
                                        "色度降噪 (Chroma NR)",
                                        &mut self.params.chroma_nr,
                                        0.0..=1.0,
                                        0.55,
                                        "",
                                        true,
                                    );
                                    pro_slider(
                                        ui,
                                        "亮度降噪 (Luma NR)",
                                        &mut self.params.luma_nr,
                                        0.0..=1.0,
                                        0.25,
                                        "",
                                        true,
                                    );
                                }
                                if mode.uses_temporal() {
                                    pro_slider(
                                        ui,
                                        "多帧时域强度 (C)",
                                        &mut self.params.temporal_nr,
                                        0.0..=1.0,
                                        0.55,
                                        "",
                                        true,
                                    );
                                    pro_slider(
                                        ui,
                                        "运动防鬼影阈值",
                                        &mut self.params.motion_thresh,
                                        0.05..=1.0,
                                        0.40,
                                        "",
                                        true,
                                    );
                                    ui.horizontal(|ui| {
                                        ui.label(
                                            egui::RichText::new("参考帧窗口:")
                                                .size(11.0)
                                                .color(TEXT_SECONDARY),
                                        );
                                        if pill_button(ui, "3帧 (实时)", self.params.temporal_window <= 3)
                                            .clicked()
                                        {
                                            self.params.temporal_window = 3;
                                        }
                                        if pill_button(ui, "5帧 (高精)", self.params.temporal_window >= 5)
                                            .clicked()
                                        {
                                            self.params.temporal_window = 5;
                                        }
                                    });
                                }

                                if mode.uses_ai() {
                                    ui.add_space(5.0);
                                    ui.horizontal(|ui| {
                                        let m_lbl = if self.ai_engine.model_name.is_empty() {
                                            "未加载模型".to_string()
                                        } else {
                                            format!("模型: {}", self.ai_engine.model_name)
                                        };
                                        ui.label(
                                            egui::RichText::new(m_lbl)
                                                .size(11.0)
                                                .color(if self.ai_engine.is_ready() {
                                                    ACCENT_PURPLE
                                                } else {
                                                    ACCENT_AMBER
                                                }),
                                        );
                                        ui.with_layout(
                                            egui::Layout::right_to_left(egui::Align::Center),
                                            |ui| {
                                                if pill_button(ui, "+ .onnx", false).clicked() {
                                                    if let Some(fp) = rfd::FileDialog::new()
                                                        .add_filter("ONNX Denoise Model", &["onnx"])
                                                        .pick_file()
                                                    {
                                                        self.ai_engine.select_model(fp);
                                                    }
                                                }
                                                if pill_button(ui, "刷新", false).clicked() {
                                                    self.ai_engine.refresh_models();
                                                }
                                            },
                                        );
                                    });

                                    let rt_txt = if self.ai_engine.is_ready() {
                                        format!("引擎: ONNX Runtime ({})", self.ai_engine.backend_label)
                                    } else if self.ai_engine.runtime_path.is_none() {
                                        "提示: 未找到 onnxruntime 动态库".to_string()
                                    } else {
                                        "提示: 请放入 .onnx 到 models/ 目录".to_string()
                                    };
                                    ui.label(
                                        egui::RichText::new(rt_txt)
                                            .size(10.5)
                                            .color(TEXT_MUTED),
                                    );

                                    pro_slider(
                                        ui,
                                        "AI 降噪混合强度",
                                        &mut self.params.ai_strength,
                                        0.0..=1.0,
                                        0.75,
                                        "",
                                        true,
                                    );

                                    if let Some(job) = &self.ai_preview_job {
                                        let prog = job.progress.lock().clone();
                                        ui.add(
                                            egui::ProgressBar::new(prog.fraction())
                                                .text(format!(
                                                    "{} ({:.1}s)",
                                                    prog.stage, prog.elapsed_sec
                                                ))
                                                .desired_height(16.0),
                                        );
                                        if pill_button(ui, "中止 AI 预览", false).clicked() {
                                            self.cancel_ai_preview();
                                        }
                                    } else {
                                        ui.horizontal(|ui| {
                                            if pill_button(
                                                ui,
                                                "✨ 预览当前帧 AI",
                                                self.ai_preview_frame == Some(self.current_frame),
                                            )
                                            .clicked()
                                            {
                                                self.start_ai_preview();
                                            }
                                            if self.ai_preview_frame == Some(self.current_frame) {
                                                if pill_button(ui, "清除预览", false).clicked() {
                                                    self.clear_ai_preview();
                                                }
                                            }
                                        });
                                        if self.ai_preview_frame == Some(self.current_frame) {
                                            ui.label(
                                                egui::RichText::new(
                                                    "✓ 当前帧已显示 AI 降噪结果（按 B 分屏对比，拖动强度实时生效）",
                                                )
                                                .size(10.5)
                                                .color(ACCENT_GREEN),
                                            );
                                        }
                                    }
                                }
                            });

                            ui.add_space(8.0);

                            // 4. Pure GPU Compute Scopes Card (Zero CPU Readback)
                            studio_card(ui, "纯 GPU 实时示波器 (零回读)", |ui| {
                                ui.horizontal_wrapped(|ui| {
                                    ui.checkbox(
                                        &mut self.show_scopes,
                                        egui::RichText::new("开启").size(11.5),
                                    );
                                    for &(lbl, mode) in &[
                                        ("波形", ScopeMode::Waveform),
                                        ("分量", ScopeMode::Parade),
                                        ("直方图", ScopeMode::Histogram),
                                        ("矢量", ScopeMode::Vectorscope),
                                    ] {
                                        if pill_button(ui, lbl, self.scope_mode == mode)
                                            .clicked()
                                        {
                                            self.scope_mode = mode;
                                        }
                                    }
                                });
                                if self.show_scopes {
                                    ui.add_space(4.0);
                                    self.draw_gpu_scope(ui);
                                }
                            });
                        });
                });
        }
    }

    pub(crate) fn draw_gpu_scope(&self, ui: &mut egui::Ui) {
        let avail_w = ui.available_width().max(180.0);
        let scope_h = (avail_w * (144.0 / 256.0)).clamp(120.0, 170.0);
        let (rect, _) =
            ui.allocate_exact_size(egui::vec2(avail_w, scope_h), egui::Sense::hover());
        let p = ui.painter_at(rect);
        if self.meta.is_some() {
            p.image(
                self.gpu.scope_egui_id,
                rect,
                egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                egui::Color32::WHITE,
            );
            if self.scope_mode == ScopeMode::Vectorscope {
                p.text(
                    egui::pos2(rect.left() + 6.0, rect.top() + 6.0),
                    egui::Align2::LEFT_TOP,
                    "I-Line 肤色线",
                    egui::FontId::proportional(9.5),
                    egui::Color32::from_rgb(200, 130, 95),
                );
            }
        } else {
            p.rect_filled(rect, 5.0, BG_CANVAS);
            p.text(
                rect.center(),
                egui::Align2::CENTER_CENTER,
                "NO SIGNAL",
                egui::FontId::monospace(11.0),
                TEXT_MUTED,
            );
        }
        p.rect_stroke(rect, 5.0, egui::Stroke::new(1.0_f32, BORDER_SUBTLE));
    }
}
