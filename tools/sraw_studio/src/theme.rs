use eframe::egui;

// Studio NLE Color Palette (DaVinci Resolve / Sony Catalyst inspired)
pub const BG_CANVAS: egui::Color32 = egui::Color32::from_rgb(10, 12, 16);
pub const BG_PANEL: egui::Color32 = egui::Color32::from_rgb(18, 20, 26);
pub const BG_CARD: egui::Color32 = egui::Color32::from_rgb(24, 27, 34);
pub const BG_ELEVATED: egui::Color32 = egui::Color32::from_rgb(33, 37, 46);
pub const BORDER_SUBTLE: egui::Color32 = egui::Color32::from_rgb(42, 47, 58);
pub const TEXT_PRIMARY: egui::Color32 = egui::Color32::from_rgb(232, 236, 244);
pub const TEXT_SECONDARY: egui::Color32 = egui::Color32::from_rgb(142, 152, 170);
pub const TEXT_MUTED: egui::Color32 = egui::Color32::from_rgb(96, 105, 122);
pub const ACCENT_CYAN: egui::Color32 = egui::Color32::from_rgb(56, 189, 248);
pub const ACCENT_CYAN_DIM: egui::Color32 = egui::Color32::from_rgb(22, 68, 92);
pub const ACCENT_AMBER: egui::Color32 = egui::Color32::from_rgb(245, 176, 65);
pub const ACCENT_RED: egui::Color32 = egui::Color32::from_rgb(244, 96, 96);
pub const ACCENT_ORANGE: egui::Color32 = egui::Color32::from_rgb(255, 122, 26);
pub const ACCENT_GREEN: egui::Color32 = egui::Color32::from_rgb(34, 197, 94);
pub const ACCENT_GREEN_DIM: egui::Color32 = egui::Color32::from_rgb(16, 51, 32);
pub const ACCENT_PURPLE: egui::Color32 = egui::Color32::from_rgb(168, 85, 247);
pub const ACCENT_PURPLE_DIM: egui::Color32 = egui::Color32::from_rgb(46, 24, 72);


pub fn install_system_fonts(ctx: &egui::Context) {
    let mut fonts = egui::FontDefinitions::default();
    let win_fonts = std::path::PathBuf::from(
        std::env::var("WINDIR").unwrap_or_else(|_| r"C:\Windows".to_string()),
    )
    .join("Fonts");
    let candidates: Vec<(&str, std::path::PathBuf)> = vec![
        ("cjk_win_ttc", win_fonts.join("msyh.ttc")),
        ("cjk_win_ttf", win_fonts.join("msyh.ttf")),
        ("cjk_mac_pf", std::path::PathBuf::from("/System/Library/Fonts/PingFang.ttc")),
        ("cjk_mac_hir", std::path::PathBuf::from("/System/Library/Fonts/Hiragino Sans GB.ttc")),
        ("cjk_mac_hei", std::path::PathBuf::from("/System/Library/Fonts/STHeiti Light.ttc")),
        ("cjk_lin_noto", std::path::PathBuf::from("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")),
        ("cjk_lin_noto2", std::path::PathBuf::from("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc")),
        ("cjk_lin_wqy", std::path::PathBuf::from("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")),
        ("segoeui", win_fonts.join("segoeui.ttf")),
    ];
    let mut loaded_cjk = false;
    for (name, path) in candidates {
        if loaded_cjk {
            break;
        }
        if let Ok(bytes) = std::fs::read(&path) {
            fonts
                .font_data
                .insert(name.to_owned(), egui::FontData::from_owned(bytes));
            if name.starts_with("cjk_") {
                fonts
                    .families
                    .entry(egui::FontFamily::Proportional)
                    .or_default()
                    .insert(0, name.to_owned());
                fonts
                    .families
                    .entry(egui::FontFamily::Monospace)
                    .or_default()
                    .push(name.to_owned());
                loaded_cjk = true;
            } else if name == "segoeui" {
                fonts
                    .families
                    .entry(egui::FontFamily::Proportional)
                    .or_default()
                    .insert(0, name.to_owned());
            }
        }
    }
    ctx.set_fonts(fonts);
}


pub fn apply_studio_theme(ctx: &egui::Context) {
    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = egui::vec2(7.0, 5.0);
    style.spacing.button_padding = egui::vec2(8.0, 4.5);
    style.spacing.window_margin = egui::Margin::same(10.0);
    style.spacing.interact_size.y = 23.0;
    style.spacing.slider_width = 160.0;

    let mut v = egui::Visuals::dark();
    v.window_fill = BG_PANEL;
    v.panel_fill = BG_PANEL;
    v.extreme_bg_color = BG_CANVAS;
    v.faint_bg_color = BG_CARD;
    v.code_bg_color = BG_CARD;
    v.override_text_color = Some(TEXT_PRIMARY);
    v.window_rounding = egui::Rounding::same(8.0);
    v.menu_rounding = egui::Rounding::same(6.0);
    v.popup_shadow = egui::epaint::Shadow {
        offset: egui::vec2(0.0, 4.0),
        blur: 14.0,
        spread: 0.0,
        color: egui::Color32::from_black_alpha(140),
    };

    v.selection.bg_fill = ACCENT_CYAN_DIM;
    v.selection.stroke = egui::Stroke::new(1.0_f32, ACCENT_CYAN);

    v.widgets.noninteractive.bg_fill = BG_CARD;
    v.widgets.noninteractive.weak_bg_fill = BG_CARD;
    v.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER_SUBTLE);
    v.widgets.noninteractive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT_SECONDARY);
    v.widgets.noninteractive.rounding = egui::Rounding::same(5.0);

    v.widgets.inactive.bg_fill = BG_ELEVATED;
    v.widgets.inactive.weak_bg_fill = BG_CARD;
    v.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER_SUBTLE);
    v.widgets.inactive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT_PRIMARY);
    v.widgets.inactive.rounding = egui::Rounding::same(5.0);

    v.widgets.hovered.bg_fill = egui::Color32::from_rgb(44, 50, 62);
    v.widgets.hovered.weak_bg_fill = egui::Color32::from_rgb(38, 43, 54);
    v.widgets.hovered.bg_stroke = egui::Stroke::new(1.0_f32, ACCENT_CYAN);
    v.widgets.hovered.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);
    v.widgets.hovered.rounding = egui::Rounding::same(5.0);

    v.widgets.active.bg_fill = ACCENT_CYAN_DIM;
    v.widgets.active.weak_bg_fill = ACCENT_CYAN_DIM;
    v.widgets.active.bg_stroke = egui::Stroke::new(1.0_f32, ACCENT_CYAN);
    v.widgets.active.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);
    v.widgets.active.rounding = egui::Rounding::same(5.0);

    style.visuals = v;
    ctx.set_style(style);
}


pub fn studio_card(ui: &mut egui::Ui, title: &str, add_contents: impl FnOnce(&mut egui::Ui)) {
    egui::Frame::none()
        .fill(BG_CARD)
        .stroke(egui::Stroke::new(1.0_f32, BORDER_SUBTLE))
        .rounding(egui::Rounding::same(7.0))
        .inner_margin(egui::Margin::symmetric(10.0, 8.0))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(
                egui::RichText::new(title)
                    .size(12.0)
                    .strong()
                    .color(TEXT_PRIMARY),
            );
            ui.add_space(4.0);
            add_contents(ui);
        });
}


pub fn pro_slider(
    ui: &mut egui::Ui,
    label: &str,
    value: &mut f32,
    range: std::ops::RangeInclusive<f32>,
    default_val: f32,
    suffix: &str,
    enabled: bool,
) {
    ui.add_enabled_ui(enabled, |ui| {
        ui.horizontal(|ui| {
            let lbl_resp = ui
                .add(
                    egui::Label::new(
                        egui::RichText::new(label)
                            .size(11.5)
                            .color(if enabled { TEXT_SECONDARY } else { TEXT_MUTED }),
                    )
                    .sense(egui::Sense::click()),
                )
                .on_hover_text("双击重置默认值");
            if lbl_resp.double_clicked() {
                *value = default_val;
            }
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let is_modified = (*value - default_val).abs() > 0.005;
                let signed_range = *range.start() < 0.0;
                let val_str = if signed_range {
                    format!("{:+.2}{}", *value, suffix)
                } else {
                    format!("{:.2}{}", *value, suffix)
                };
                ui.label(
                    egui::RichText::new(val_str)
                        .monospace()
                        .size(11.0)
                        .color(if !enabled {
                            TEXT_MUTED
                        } else if is_modified {
                            ACCENT_CYAN
                        } else {
                            TEXT_SECONDARY
                        }),
                );
            });
        });
        ui.spacing_mut().slider_width = ui.available_width();
        let resp = ui.add(
            egui::Slider::new(value, range)
                .show_value(false)
                .trailing_fill(true),
        );
        if resp.double_clicked() {
            *value = default_val;
        }
    });
}


pub fn pill_button(ui: &mut egui::Ui, text: &str, active: bool) -> egui::Response {
    let bg = if active { ACCENT_CYAN_DIM } else { BG_CARD };
    let stroke = if active { ACCENT_CYAN } else { BORDER_SUBTLE };
    let fg = if active {
        egui::Color32::WHITE
    } else {
        TEXT_PRIMARY
    };
    ui.add(
        egui::Button::new(egui::RichText::new(text).size(11.5).color(fg))
            .fill(bg)
            .stroke(egui::Stroke::new(1.0_f32, stroke))
            .rounding(egui::Rounding::same(5.0)),
    )
}

