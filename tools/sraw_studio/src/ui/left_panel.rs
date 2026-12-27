use std::path::PathBuf;
use crate::app::SrawPlayerApp;
use crate::theme::*;
#[cfg(target_os = "windows")]
use crate::vfs_mount::available_drive_letters;
use crate::vfs_mount::{open_in_file_manager, FuseRuntimeStatus};
use eframe::egui;

impl SrawPlayerApp {
    pub(crate) fn draw_left_studio_panel(&mut self, ctx: &egui::Context) {
        if !self.show_library {
            return;
        }
        let mut clip_to_open: Option<PathBuf> = None;
        let mut status_update: Option<(String, bool)> = None;
        let mut hide_to_tray_requested = false;
        let current_path = self.meta.as_ref().map(|m| m.path.clone());

        egui::SidePanel::left("studio_left_panel")
            .default_width(264.0)
            .min_width(235.0)
            .max_width(340.0)
            .frame(
                egui::Frame::none()
                    .fill(BG_PANEL)
                    .inner_margin(egui::Margin::symmetric(10.0, 10.0))
                    .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE)),
            )
            .show(ctx, |ui| {
                // ---------- UPPER: CLIP LIBRARY ----------
                ui.horizontal(|ui| {
                    ui.label(
                        egui::RichText::new(format!("素材库 ({})", self.clip_library.len()))
                            .strong()
                            .size(13.0)
                            .color(TEXT_PRIMARY),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if pill_button(ui, "+ 目录", false)
                            .on_hover_text("选择包含 .SRAW 素材的文件夹")
                            .clicked()
                        {
                            if let Some(dir) = rfd::FileDialog::new().pick_folder() {
                                self.open_folder(&dir);
                            }
                        }
                    });
                });
                ui.add_space(6.0);

                let orphan_reserve = if self.vfs_mount.has_orphan_mounts() { 48.0 } else { 0.0 };
                let mount_reserve = (if self.vfs_mount.show_advanced { 286.0 } else { 208.0 }) + orphan_reserve;
                let list_h = (ui.available_height() - mount_reserve).max(120.0);

                egui::ScrollArea::vertical()
                    .id_salt("clip_library_scroll")
                    .max_height(list_h)
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        if self.clip_library.is_empty() {
                            egui::Frame::none()
                                .fill(BG_CARD)
                                .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE))
                                .rounding(egui::Rounding::same(6.0))
                                .inner_margin(egui::Margin::symmetric(10.0, 18.0))
                                .show(ui, |ui| {
                                    ui.vertical_centered(|ui| {
                                        ui.label(
                                            egui::RichText::new("拖入 .SRAW 或文件夹")
                                                .size(12.0)
                                                .color(TEXT_SECONDARY),
                                        );
                                        ui.add_space(4.0);
                                        ui.label(
                                            egui::RichText::new("支持点击即播与一键挂载 DNG")
                                                .size(10.5)
                                                .color(TEXT_MUTED),
                                        );
                                    });
                                });
                        } else {
                            for item in &self.clip_library {
                                let is_active = current_path
                                    .as_ref()
                                    .map(|cp| cp == &item.path)
                                    .unwrap_or(false);
                                let card_bg = if is_active { BG_ELEVATED } else { BG_CARD };
                                let border = if is_active { ACCENT_ORANGE } else { BORDER_SUBTLE };

                                let resp = egui::Frame::none()
                                    .fill(card_bg)
                                    .stroke(egui::Stroke::new(if is_active { 1.2_f32 } else { 1.0_f32 }, border))
                                    .rounding(egui::Rounding::same(6.0))
                                    .inner_margin(egui::Margin::symmetric(8.0, 6.0))
                                    .show(ui, |ui| {
                                        ui.set_width(ui.available_width());
                                        ui.horizontal(|ui| {
                                            if is_active {
                                                let (bar_rect, _) = ui.allocate_exact_size(
                                                    egui::vec2(3.0, 32.0),
                                                    egui::Sense::hover(),
                                                );
                                                ui.painter().rect_filled(bar_rect, 1.5, ACCENT_ORANGE);
                                            }
                                            ui.vertical(|ui| {
                                                ui.horizontal(|ui| {
                                                    ui.label(
                                                        egui::RichText::new(&item.file_name)
                                                            .strong()
                                                            .size(12.0)
                                                            .color(if is_active {
                                                                egui::Color32::WHITE
                                                            } else {
                                                                TEXT_PRIMARY
                                                            }),
                                                    );
                                                    ui.with_layout(
                                                        egui::Layout::right_to_left(egui::Align::Center),
                                                        |ui| {
                                                            ui.label(
                                                                egui::RichText::new(&item.duration_str)
                                                                    .monospace()
                                                                    .size(10.5)
                                                                    .color(TEXT_MUTED),
                                                            );
                                                        },
                                                    );
                                                });
                                                let wav_tag = if item.has_wav { " · WAV" } else { "" };
                                                let gyro_tag = if item.has_gyro { " · GYRO" } else { "" };
                                                ui.label(
                                                    egui::RichText::new(format!(
                                                        "{}×{} · {:.2}p · {}{}{}",
                                                        item.active_w,
                                                        item.active_h,
                                                        item.fps,
                                                        item.format_label,
                                                        wav_tag,
                                                        gyro_tag
                                                    ))
                                                    .size(10.5)
                                                    .color(TEXT_SECONDARY),
                                                );
                                            });
                                        });
                                    })
                                    .response
                                    .interact(egui::Sense::click());

                                if resp.clicked() && !is_active {
                                    clip_to_open = Some(item.path.clone());
                                }
                                ui.add_space(4.0);
                            }
                        }
                    });

                ui.add_space(6.0);
                ui.separator();
                ui.add_space(6.0);

                // ---------- LOWER: DNG VIRTUAL MOUNT CARD ----------
                ui.horizontal(|ui| {
                    ui.label(
                        egui::RichText::new("DNG 虚拟挂载")
                            .strong()
                            .size(13.0)
                            .color(TEXT_PRIMARY),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        match &self.vfs_mount.runtime_status {
                            FuseRuntimeStatus::Ready(label) => {
                                egui::Frame::none()
                                    .fill(ACCENT_GREEN_DIM)
                                    .stroke(egui::Stroke::new(1.0_f32, ACCENT_GREEN))
                                    .rounding(egui::Rounding::same(10.0))
                                    .inner_margin(egui::Margin::symmetric(6.0, 1.5))
                                    .show(ui, |ui| {
                                        ui.label(
                                            egui::RichText::new(format!("● {}", label))
                                                .size(10.0)
                                                .strong()
                                                .color(ACCENT_GREEN),
                                        );
                                    });
                            }
                            FuseRuntimeStatus::Missing { label, install_cmd } => {
                                let cmd_copy = install_cmd.clone();
                                if ui
                                    .add(
                                        egui::Button::new(
                                            egui::RichText::new(format!("▲ {}", label))
                                                .size(10.0)
                                                .color(ACCENT_AMBER),
                                        )
                                        .fill(egui::Color32::from_rgb(46, 34, 16))
                                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_AMBER))
                                        .rounding(egui::Rounding::same(10.0)),
                                    )
                                    .on_hover_text(format!("点击复制安装命令: {}", cmd_copy))
                                    .clicked()
                                {
                                    ctx.copy_text(cmd_copy.clone());
                                    status_update = Some((
                                        format!("已复制运行时安装命令: {}", cmd_copy),
                                        false,
                                    ));
                                }
                            }
                        }
                    });
                });

                ui.add_space(6.0);
                let mounted = self.vfs_mount.is_mounted();

                // Source folder row
                ui.horizontal(|ui| {
                    ui.label(egui::RichText::new("源目录:").size(11.0).color(TEXT_SECONDARY));
                    let src_label = self
                        .vfs_mount
                        .src_dir
                        .as_ref()
                        .and_then(|p| p.file_name().map(|n| n.to_string_lossy().to_string()))
                        .unwrap_or_else(|| "未选择".to_string());
                    let lbl = ui.label(
                        egui::RichText::new(src_label)
                            .monospace()
                            .size(11.0)
                            .color(if self.vfs_mount.src_dir.is_some() {
                                TEXT_PRIMARY
                            } else {
                                TEXT_MUTED
                            }),
                    );
                    if let Some(ref full) = self.vfs_mount.src_dir {
                        lbl.on_hover_text(full.display().to_string());
                    }
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.add_enabled_ui(!mounted, |ui| {
                            if pill_button(ui, "选择", false).clicked() {
                                if let Some(dir) = rfd::FileDialog::new().pick_folder() {
                                    self.open_folder(&dir);
                                }
                            }
                        });
                    });
                });

                // Mount point selector
                ui.horizontal(|ui| {
                    #[cfg(target_os = "windows")]
                    {
                        ui.label(egui::RichText::new("挂载盘符:").size(11.0).color(TEXT_SECONDARY));
                        ui.add_enabled_ui(!mounted, |ui| {
                            egui::ComboBox::from_id_salt("mount_drive_combo")
                                .selected_text(&self.vfs_mount.mount_point)
                                .width(84.0)
                                .show_ui(ui, |ui| {
                                    for d in available_drive_letters() {
                                        ui.selectable_value(&mut self.vfs_mount.mount_point, d.clone(), d);
                                    }
                                });
                        });
                    }
                    #[cfg(not(target_os = "windows"))]
                    {
                        ui.label(egui::RichText::new("挂载点:").size(11.0).color(TEXT_SECONDARY));
                        ui.add_enabled_ui(!mounted, |ui| {
                            ui.add(
                                egui::TextEdit::singleline(&mut self.vfs_mount.mount_point)
                                    .desired_width(145.0)
                                    .font(egui::TextStyle::Monospace),
                            );
                        });
                    }
                });

                ui.add_space(6.0);

                // Primary action buttons
                if self.vfs_mount.has_orphan_mounts() {
                    let desc = if !self.vfs_mount.orphan_drives.is_empty() {
                        format!(
                            "检测到上次异常退出残留虚拟盘 ({})",
                            self.vfs_mount.orphan_drives.join(", ")
                        )
                    } else {
                        format!(
                            "检测到 {} 个残留 srawfs 挂载进程",
                            self.vfs_mount.orphan_pids.len()
                        )
                    };
                    egui::Frame::none()
                        .fill(egui::Color32::from_rgb(54, 28, 22))
                        .stroke(egui::Stroke::new(1.0_f32, ACCENT_AMBER))
                        .rounding(egui::Rounding::same(5.0))
                        .inner_margin(egui::Margin::symmetric(7.0, 5.0))
                        .show(ui, |ui| {
                            ui.label(
                                egui::RichText::new(desc)
                                    .size(10.5)
                                    .color(ACCENT_AMBER),
                            );
                            ui.add_space(3.0);
                            if ui
                                .add_sized(
                                    egui::vec2(ui.available_width(), 22.0),
                                    egui::Button::new(
                                        egui::RichText::new("⏏ 强制卸载残留虚拟盘")
                                            .strong()
                                            .size(11.0)
                                            .color(egui::Color32::WHITE),
                                    )
                                    .fill(egui::Color32::from_rgb(165, 52, 46))
                                    .rounding(egui::Rounding::same(4.0)),
                                )
                                .clicked()
                            {
                                let msg = self.vfs_mount.force_cleanup_orphan_mounts();
                                let is_err = self.vfs_mount.has_orphan_mounts();
                                status_update = Some((msg, is_err));
                            }
                        });
                    ui.add_space(5.0);
                }

                ui.horizontal(|ui| {
                    let half = (ui.available_width() - 7.0) * 0.5;
                    if !mounted {
                        let can_mount = self.vfs_mount.src_dir.is_some() && self.vfs_mount.is_runtime_ready();
                        ui.add_enabled_ui(can_mount, |ui| {
                            if ui
                                .add_sized(
                                    egui::vec2(ui.available_width(), 28.0),
                                    egui::Button::new(
                                        egui::RichText::new("▶ 挂载为 CinemaDNG")
                                            .strong()
                                            .size(12.0)
                                            .color(egui::Color32::WHITE),
                                    )
                                    .fill(if can_mount { ACCENT_ORANGE } else { BG_ELEVATED })
                                    .rounding(egui::Rounding::same(5.0)),
                                )
                                .clicked()
                            {
                                match self.vfs_mount.mount() {
                                    Ok(m) => status_update = Some((m, false)),
                                    Err(e) => status_update = Some((e, true)),
                                }
                            }
                        });
                    } else {
                        if ui
                            .add_sized(
                                egui::vec2(half, 28.0),
                                egui::Button::new(
                                    egui::RichText::new("⏏ 安全卸载")
                                        .strong()
                                        .size(11.5)
                                        .color(ACCENT_RED),
                                )
                                .fill(egui::Color32::from_rgb(54, 24, 26))
                                .stroke(egui::Stroke::new(1.0_f32, ACCENT_RED))
                                .rounding(egui::Rounding::same(5.0)),
                            )
                            .clicked()
                        {
                            let msg = self.vfs_mount.unmount();
                            status_update = Some((msg, false));
                        }
                        if ui
                            .add_sized(
                                egui::vec2(half, 28.0),
                                egui::Button::new(
                                    egui::RichText::new("📂 打开虚拟盘")
                                        .strong()
                                        .size(11.5)
                                        .color(egui::Color32::WHITE),
                                )
                                .fill(ACCENT_CYAN_DIM)
                                .stroke(egui::Stroke::new(1.0_f32, ACCENT_CYAN))
                                .rounding(egui::Rounding::same(5.0)),
                            )
                            .clicked()
                        {
                            let mp = self
                                .vfs_mount
                                .mounted_point
                                .as_deref()
                                .unwrap_or(&self.vfs_mount.mount_point);
                            open_in_file_manager(mp);
                        }
                    }
                });

                if self.tray.is_active() {
                    if mounted {
                        ui.add_space(4.0);
                        if ui
                            .add_sized(
                                egui::vec2(ui.available_width(), 24.0),
                                egui::Button::new(
                                    egui::RichText::new("隐藏到托盘（保持后台挂载）")
                                        .size(11.0)
                                        .color(TEXT_PRIMARY),
                                )
                                .fill(BG_ELEVATED)
                                .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE))
                                .rounding(egui::Rounding::same(5.0)),
                            )
                            .on_hover_text("隐藏主窗口以释放任务栏，虚拟 DNG 盘继续后台运行；点击系统托盘图标可随时恢复")
                            .clicked()
                        {
                            hide_to_tray_requested = true;
                        }
                    }
                    ui.add_space(3.0);
                    ui.checkbox(
                        &mut self.minimize_to_tray_on_close,
                        egui::RichText::new("已挂载时点关闭最小化到托盘")
                            .size(10.5)
                            .color(TEXT_SECONDARY),
                    )
                    .on_hover_text("开启后，已挂载虚拟盘时点击窗口关闭按钮将自动隐藏到托盘而不卸载");
                }

                ui.add_space(5.0);

                // Compact params + collapsible advanced controls
                ui.horizontal(|ui| {
                    let toggle_lbl = if self.vfs_mount.show_advanced {
                        "▾ 参数"
                    } else {
                        "▸ 参数"
                    };
                    if ui
                        .add(
                            egui::Button::new(
                                egui::RichText::new(toggle_lbl)
                                    .size(10.5)
                                    .color(TEXT_SECONDARY),
                            )
                            .frame(false),
                        )
                        .clicked()
                    {
                        self.vfs_mount.show_advanced = !self.vfs_mount.show_advanced;
                    }
                    ui.label(
                        egui::RichText::new(format!(
                            "{}MB · {}T · 预取{}",
                            self.vfs_mount.cache_mb,
                            self.vfs_mount.threads,
                            self.vfs_mount.prefetch
                        ))
                        .monospace()
                        .size(10.0)
                        .color(TEXT_MUTED),
                    );
                });

                if self.vfs_mount.show_advanced {
                    ui.add_space(4.0);
                    ui.add_enabled_ui(!mounted, |ui| {
                        ui.horizontal(|ui| {
                            ui.label(egui::RichText::new("缓存 MB").size(10.5).color(TEXT_SECONDARY));
                            ui.add(egui::Slider::new(&mut self.vfs_mount.cache_mb, 128..=4096).step_by(128.0));
                        });
                        ui.horizontal(|ui| {
                            ui.label(egui::RichText::new("解码线程").size(10.5).color(TEXT_SECONDARY));
                            ui.add(egui::Slider::new(&mut self.vfs_mount.threads, 1..=8));
                        });
                        ui.horizontal(|ui| {
                            ui.label(egui::RichText::new("顺序预取").size(10.5).color(TEXT_SECONDARY));
                            ui.add(egui::Slider::new(&mut self.vfs_mount.prefetch, 0..=8));
                        });
                    });
                    ui.horizontal(|ui| {
                        let running = self
                            .vfs_mount
                            .benchmark_running
                            .load(std::sync::atomic::Ordering::Relaxed);
                        ui.add_enabled_ui(!running && self.vfs_mount.src_dir.is_some(), |ui| {
                            if pill_button(ui, if running { "测速中..." } else { "实机测速" }, false)
                                .clicked()
                            {
                                self.vfs_mount.run_benchmark_async();
                            }
                        });
                        if let Some(ref res) = *self.vfs_mount.benchmark_result.lock() {
                            ui.label(
                                egui::RichText::new(res)
                                    .monospace()
                                    .size(10.0)
                                    .color(ACCENT_GREEN),
                            );
                        }
                    });
                }
            });

        if let Some(p) = clip_to_open {
            self.open_sraw(&p);
        }
        if let Some((msg, is_err)) = status_update {
            self.set_status(msg, is_err);
        }
        if hide_to_tray_requested {
            self.hide_to_tray(ctx, true);
        }
    }
}
