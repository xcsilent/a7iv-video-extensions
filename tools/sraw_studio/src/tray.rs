//! Native system tray support for SRAW Studio.
//!
//! On Windows, uses pure Win32 `Shell_NotifyIconW` on a dedicated hidden
//! message-window thread (zero external crate dependencies) so mounted SRAW
//! virtual drives can stay active in the background without occupying the
//! taskbar. On non-Windows platforms, exposes a no-op stub with the same API.

/// Events emitted from the system tray thread to `SrawPlayerApp`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayEvent {
    Show,
    Hide,
    Unmount,
    Exit,
}

/// Build the tray tooltip string reflecting current VFS mount state.
pub fn build_tooltip_text(mounted_point: Option<&str>) -> String {
    match mounted_point {
        Some(mp) if !mp.is_empty() => format!("SRAW Studio — 已挂载 {}", mp),
        _ => "SRAW Studio — 未挂载虚拟盘".to_string(),
    }
}

#[cfg(target_os = "windows")]
mod imp {
    use super::{build_tooltip_text, TrayEvent};
    use crate::vfs_mount::open_in_file_manager;
    use eframe::egui;
    use parking_lot::Mutex;
    use std::collections::VecDeque;
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
    use std::sync::Arc;
    use std::thread::{self, JoinHandle};

    type Hwnd = *mut c_void;
    type Hinstance = *mut c_void;
    type Hicon = *mut c_void;
    type Hcursor = *mut c_void;
    type Hbrush = *mut c_void;
    type Hmenu = *mut c_void;

    const WM_NULL: u32 = 0x0000;
    const WM_DESTROY: u32 = 0x0002;
    const WM_CLOSE: u32 = 0x0010;
    const WM_CANCELMODE: u32 = 0x001F;
    const WM_CONTEXTMENU: u32 = 0x007B;
    const WM_LBUTTONUP: u32 = 0x0202;
    const WM_LBUTTONDBLCLK: u32 = 0x0203;
    const WM_RBUTTONUP: u32 = 0x0205;
    const WM_APP: u32 = 0x8000;

    const WM_TRAY_ICON: u32 = WM_APP + 1;
    const WM_TRAY_UPDATE_TIP: u32 = WM_APP + 2;
    const WM_TRAY_BALLOON: u32 = WM_APP + 3;
    const WM_TRAY_QUIT: u32 = WM_APP + 4;

    const NIM_ADD: u32 = 0x0000_0000;
    const NIM_MODIFY: u32 = 0x0000_0001;
    const NIM_DELETE: u32 = 0x0000_0002;

    const NIF_MESSAGE: u32 = 0x0000_0001;
    const NIF_ICON: u32 = 0x0000_0002;
    const NIF_TIP: u32 = 0x0000_0004;
    const NIF_INFO: u32 = 0x0000_0010;

    const NIIF_INFO: u32 = 0x0000_0001;

    const IMAGE_ICON: u32 = 1;
    const LR_DEFAULTSIZE: u32 = 0x0000_0040;
    const LR_SHARED: u32 = 0x0000_8000;
    const IDI_APPLICATION: usize = 32512;

    const SW_HIDE: i32 = 0;
    const SW_SHOW: i32 = 5;
    const SW_RESTORE: i32 = 9;
    const GW_OWNER: u32 = 4;
    const GWLP_USERDATA: i32 = -21;

    const MF_STRING: u32 = 0x0000_0000;
    const MF_GRAYED: u32 = 0x0000_0001;
    const MF_DISABLED: u32 = 0x0000_0002;
    const MF_SEPARATOR: u32 = 0x0000_0800;

    const TPM_RIGHTBUTTON: u32 = 0x0002;
    const TPM_BOTTOMALIGN: u32 = 0x0020;
    const TPM_NONOTIFY: u32 = 0x0080;
    const TPM_RETURNCMD: u32 = 0x0100;

    const TRAY_ICON_UID: u32 = 1;

    const IDM_TOGGLE_VISIBILITY: usize = 1001;
    const IDM_STATUS_INFO: usize = 1002;
    const IDM_OPEN_MOUNT: usize = 1003;
    const IDM_UNMOUNT: usize = 1004;
    const IDM_EXIT: usize = 1005;

    #[repr(C)]
    struct Guid {
        data1: u32,
        data2: u16,
        data3: u16,
        data4: [u8; 8],
    }

    #[repr(C)]
    struct Point {
        x: i32,
        y: i32,
    }

    #[repr(C)]
    struct Msg {
        hwnd: Hwnd,
        message: u32,
        w_param: usize,
        l_param: isize,
        time: u32,
        pt: Point,
    }

    #[repr(C)]
    struct WndClassExW {
        cb_size: u32,
        style: u32,
        lpfn_wnd_proc: Option<unsafe extern "system" fn(Hwnd, u32, usize, isize) -> isize>,
        cb_cls_extra: i32,
        cb_wnd_extra: i32,
        h_instance: Hinstance,
        h_icon: Hicon,
        h_cursor: Hcursor,
        hbr_background: Hbrush,
        lpsz_menu_name: *const u16,
        lpsz_class_name: *const u16,
        h_icon_sm: Hicon,
    }

    #[repr(C)]
    struct NotifyIconDataW {
        cb_size: u32,
        h_wnd: Hwnd,
        u_id: u32,
        u_flags: u32,
        u_callback_message: u32,
        h_icon: Hicon,
        sz_tip: [u16; 128],
        dw_state: u32,
        dw_state_mask: u32,
        sz_info: [u16; 256],
        u_timeout_or_version: u32,
        sz_info_title: [u16; 64],
        dw_info_flags: u32,
        guid_item: Guid,
        h_balloon_icon: Hicon,
    }

    #[cfg(target_pointer_width = "64")]
    const _: () = assert!(std::mem::size_of::<NotifyIconDataW>() == 976);
    #[cfg(target_pointer_width = "64")]
    const _: () = assert!(std::mem::size_of::<WndClassExW>() == 80);

    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleW(module_name: *const u16) -> Hinstance;
        fn GetCurrentThreadId() -> u32;
    }

    #[link(name = "user32")]
    extern "system" {
        fn RegisterClassExW(wc: *const WndClassExW) -> u16;
        fn CreateWindowExW(
            ex_style: u32,
            class_name: *const u16,
            window_name: *const u16,
            style: u32,
            x: i32,
            y: i32,
            width: i32,
            height: i32,
            parent: Hwnd,
            menu: Hmenu,
            instance: Hinstance,
            param: *const c_void,
        ) -> Hwnd;
        fn DefWindowProcW(hwnd: Hwnd, msg: u32, wparam: usize, lparam: isize) -> isize;
        fn DestroyWindow(hwnd: Hwnd) -> i32;
        fn GetMessageW(msg: *mut Msg, hwnd: Hwnd, min_filter: u32, max_filter: u32) -> i32;
        fn TranslateMessage(msg: *const Msg) -> i32;
        fn DispatchMessageW(msg: *const Msg) -> isize;
        fn PostMessageW(hwnd: Hwnd, msg: u32, wparam: usize, lparam: isize) -> i32;
        fn PostQuitMessage(exit_code: i32);
        fn CreatePopupMenu() -> Hmenu;
        fn AppendMenuW(menu: Hmenu, flags: u32, new_item_id: usize, new_item: *const u16) -> i32;
        fn SetMenuDefaultItem(menu: Hmenu, item: u32, by_pos: u32) -> i32;
        fn TrackPopupMenu(
            menu: Hmenu,
            flags: u32,
            x: i32,
            y: i32,
            reserved: i32,
            hwnd: Hwnd,
            rect: *const c_void,
        ) -> i32;
        fn DestroyMenu(menu: Hmenu) -> i32;
        fn EndMenu() -> i32;
        fn GetCursorPos(pt: *mut Point) -> i32;
        fn SetForegroundWindow(hwnd: Hwnd) -> i32;
        fn ShowWindow(hwnd: Hwnd, cmd_show: i32) -> i32;
        fn ShowWindowAsync(hwnd: Hwnd, cmd_show: i32) -> i32;
        fn IsIconic(hwnd: Hwnd) -> i32;
        fn IsWindowVisible(hwnd: Hwnd) -> i32;
        fn GetWindow(hwnd: Hwnd, cmd: u32) -> Hwnd;
        fn GetWindowTextW(hwnd: Hwnd, lp_string: *mut u16, max_count: i32) -> i32;
        fn EnumThreadWindows(
            thread_id: u32,
            cb: unsafe extern "system" fn(Hwnd, isize) -> i32,
            lparam: isize,
        ) -> i32;
        fn LoadImageW(
            hinst: Hinstance,
            name: *const u16,
            img_type: u32,
            cx: i32,
            cy: i32,
            fu_load: u32,
        ) -> *mut c_void;
        fn LoadIconW(hinst: Hinstance, icon_name: *const u16) -> Hicon;
        fn RegisterWindowMessageW(msg: *const u16) -> u32;
        fn GetWindowLongPtrW(hwnd: Hwnd, index: i32) -> isize;
        fn SetWindowLongPtrW(hwnd: Hwnd, index: i32, new_long: isize) -> isize;
    }

    #[link(name = "shell32")]
    extern "system" {
        fn Shell_NotifyIconW(dw_message: u32, lp_data: *const NotifyIconDataW) -> i32;
    }

    pub(super) fn encode_wide_nul(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub(super) fn copy_wide_fixed<const N: usize>(dst: &mut [u16; N], s: &str) {
        dst.fill(0);
        if N == 0 {
            return;
        }
        let max_units = N - 1;
        let mut idx = 0usize;
        for ch in s.chars() {
            let mut buf = [0u16; 2];
            let encoded = ch.encode_utf16(&mut buf);
            if idx + encoded.len() > max_units {
                break;
            }
            dst[idx..idx + encoded.len()].copy_from_slice(encoded);
            idx += encoded.len();
        }
        dst[idx] = 0;
    }

    struct TrayShared {
        egui_ctx: egui::Context,
        main_hwnd: AtomicIsize,
        tray_hwnd: AtomicIsize,
        active: AtomicBool,
        hidden: AtomicBool,
        force_exit: AtomicBool,
        shutdown_requested: AtomicBool,
        menu_open: AtomicBool,
        mounted_point: Mutex<Option<String>>,
        pending_balloon: Mutex<Option<(String, String)>>,
        events: Mutex<VecDeque<TrayEvent>>,
        taskbar_created_msg: std::sync::atomic::AtomicU32,
        icon_handle: AtomicIsize,
    }

    impl TrayShared {
        fn show_main_window(&self) {
            if self.shutdown_requested.load(Ordering::SeqCst) {
                return;
            }
            self.hidden.store(false, Ordering::SeqCst);
            let raw = self.main_hwnd.load(Ordering::SeqCst);
            if raw != 0 {
                let hwnd = raw as Hwnd;
                unsafe {
                    // Use ShowWindowAsync across threads so the tray thread never blocks
                    // waiting on the UI thread message pump (prevents ABBA deadlock during on_exit).
                    if IsIconic(hwnd) != 0 {
                        let _ = ShowWindowAsync(hwnd, SW_RESTORE);
                    } else {
                        let _ = ShowWindowAsync(hwnd, SW_SHOW);
                    }
                    let _ = SetForegroundWindow(hwnd);
                }
            }
            self.egui_ctx
                .send_viewport_cmd(egui::ViewportCommand::Visible(true));
            self.egui_ctx
                .send_viewport_cmd(egui::ViewportCommand::Minimized(false));
            self.egui_ctx
                .send_viewport_cmd(egui::ViewportCommand::Focus);
            self.egui_ctx.request_repaint();
        }

        fn push_event(&self, ev: TrayEvent) {
            self.events.lock().push_back(ev);
        }
    }

    unsafe fn make_nid(hwnd: Hwnd, icon: Hicon, tip: &str) -> NotifyIconDataW {
        let mut nid: NotifyIconDataW = std::mem::zeroed();
        nid.cb_size = std::mem::size_of::<NotifyIconDataW>() as u32;
        nid.h_wnd = hwnd;
        nid.u_id = TRAY_ICON_UID;
        nid.u_flags = NIF_MESSAGE | NIF_ICON | NIF_TIP;
        nid.u_callback_message = WM_TRAY_ICON;
        nid.h_icon = icon;
        copy_wide_fixed(&mut nid.sz_tip, tip);
        nid
    }

    unsafe fn add_tray_icon(hwnd: Hwnd, shared: &TrayShared) -> bool {
        let icon = shared.icon_handle.load(Ordering::SeqCst) as Hicon;
        let mp = shared.mounted_point.lock().clone();
        let tip = build_tooltip_text(mp.as_deref());
        let nid = make_nid(hwnd, icon, &tip);
        Shell_NotifyIconW(NIM_ADD, &nid) != 0
    }

    unsafe fn update_tray_tooltip(hwnd: Hwnd, shared: &TrayShared) {
        let mp = shared.mounted_point.lock().clone();
        let tip = build_tooltip_text(mp.as_deref());
        let mut nid: NotifyIconDataW = std::mem::zeroed();
        nid.cb_size = std::mem::size_of::<NotifyIconDataW>() as u32;
        nid.h_wnd = hwnd;
        nid.u_id = TRAY_ICON_UID;
        nid.u_flags = NIF_TIP;
        copy_wide_fixed(&mut nid.sz_tip, &tip);
        let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
    }

    unsafe fn show_tray_balloon(hwnd: Hwnd, shared: &TrayShared) {
        let Some((title, body)) = shared.pending_balloon.lock().take() else {
            return;
        };
        let mut nid: NotifyIconDataW = std::mem::zeroed();
        nid.cb_size = std::mem::size_of::<NotifyIconDataW>() as u32;
        nid.h_wnd = hwnd;
        nid.u_id = TRAY_ICON_UID;
        nid.u_flags = NIF_INFO;
        nid.dw_info_flags = NIIF_INFO;
        copy_wide_fixed(&mut nid.sz_info_title, &title);
        copy_wide_fixed(&mut nid.sz_info, &body);
        let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
    }

    unsafe fn remove_tray_icon(hwnd: Hwnd) {
        let mut nid: NotifyIconDataW = std::mem::zeroed();
        nid.cb_size = std::mem::size_of::<NotifyIconDataW>() as u32;
        nid.h_wnd = hwnd;
        nid.u_id = TRAY_ICON_UID;
        let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
    }

    unsafe fn show_context_menu(hwnd: Hwnd, shared: &TrayShared) {
        let menu = CreatePopupMenu();
        if menu.is_null() {
            return;
        }

        let is_hidden = shared.hidden.load(Ordering::SeqCst);
        let mounted_mp = shared.mounted_point.lock().clone();

        let toggle_label = if is_hidden {
            "显示 SRAW Studio"
        } else {
            "隐藏到托盘"
        };
        let w_toggle = encode_wide_nul(toggle_label);
        let _ = AppendMenuW(menu, MF_STRING, IDM_TOGGLE_VISIBILITY, w_toggle.as_ptr());
        let _ = SetMenuDefaultItem(menu, IDM_TOGGLE_VISIBILITY as u32, 0);

        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, std::ptr::null());

        let status_label = match mounted_mp.as_deref() {
            Some(mp) => format!("● 已挂载虚拟盘: {}", mp),
            None => "○ 未挂载虚拟盘".to_string(),
        };
        let w_status = encode_wide_nul(&status_label);
        let _ = AppendMenuW(
            menu,
            MF_STRING | MF_GRAYED | MF_DISABLED,
            IDM_STATUS_INFO,
            w_status.as_ptr(),
        );

        if let Some(ref mp) = mounted_mp {
            let w_open = encode_wide_nul(&format!("打开虚拟盘 ({})", mp));
            let _ = AppendMenuW(menu, MF_STRING, IDM_OPEN_MOUNT, w_open.as_ptr());

            let w_unmount = encode_wide_nul("安全卸载虚拟盘");
            let _ = AppendMenuW(menu, MF_STRING, IDM_UNMOUNT, w_unmount.as_ptr());
        }

        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, std::ptr::null());

        let exit_label = if mounted_mp.is_some() {
            "卸载并退出"
        } else {
            "退出 SRAW Studio"
        };
        let w_exit = encode_wide_nul(exit_label);
        let _ = AppendMenuW(menu, MF_STRING, IDM_EXIT, w_exit.as_ptr());

        let mut pt = Point { x: 0, y: 0 };
        let _ = GetCursorPos(&mut pt);
        // Win32 requirement: foreground the owner window before TrackPopupMenu so
        // clicking outside dismisses the menu cleanly.
        let _ = SetForegroundWindow(hwnd);
        shared.menu_open.store(true, Ordering::SeqCst);
        let cmd = TrackPopupMenu(
            menu,
            TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_NONOTIFY | TPM_RETURNCMD,
            pt.x,
            pt.y,
            0,
            hwnd,
            std::ptr::null(),
        ) as usize;
        shared.menu_open.store(false, Ordering::SeqCst);
        let _ = PostMessageW(hwnd, WM_NULL, 0, 0);
        let _ = DestroyMenu(menu);

        // If shutdown was requested while the modal menu loop was open, remove the tray icon
        // here too (in case WM_CANCELMODE ended the menu before WM_TRAY_QUIT ran) and destroy
        // the tray window cleanly without re-posting WM_TRAY_QUIT.
        if shared.shutdown_requested.load(Ordering::SeqCst) {
            shared.active.store(false, Ordering::SeqCst);
            remove_tray_icon(hwnd);
            let _ = DestroyWindow(hwnd);
            return;
        }

        match cmd {
            IDM_TOGGLE_VISIBILITY => {
                if is_hidden {
                    shared.show_main_window();
                    shared.push_event(TrayEvent::Show);
                } else {
                    shared.push_event(TrayEvent::Hide);
                    shared.egui_ctx.request_repaint();
                }
            }
            IDM_OPEN_MOUNT => {
                if let Some(mp) = shared.mounted_point.lock().clone() {
                    open_in_file_manager(&mp);
                }
            }
            IDM_UNMOUNT => {
                shared.push_event(TrayEvent::Unmount);
                if shared.hidden.load(Ordering::SeqCst) {
                    // Wake hidden window so update() executes unmount cleanly and shows status.
                    shared.show_main_window();
                } else {
                    shared.egui_ctx.request_repaint();
                }
            }
            IDM_EXIT => {
                shared.force_exit.store(true, Ordering::SeqCst);
                shared.hidden.store(false, Ordering::SeqCst);
                shared.push_event(TrayEvent::Exit);
                let main_raw = shared.main_hwnd.load(Ordering::SeqCst);
                if main_raw != 0 {
                    let _ = PostMessageW(main_raw as Hwnd, WM_CLOSE, 0, 0);
                } else {
                    shared
                        .egui_ctx
                        .send_viewport_cmd(egui::ViewportCommand::Close);
                }
                shared.egui_ctx.request_repaint();
            }
            _ => {}
        }
    }

    unsafe extern "system" fn tray_wnd_proc(
        hwnd: Hwnd,
        msg: u32,
        wparam: usize,
        lparam: isize,
    ) -> isize {
        let user_ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *const TrayShared;
        if !user_ptr.is_null() {
            let shared = &*user_ptr;
            let taskbar_msg = shared.taskbar_created_msg.load(Ordering::Relaxed);
            if taskbar_msg != 0 && msg == taskbar_msg {
                let ok = add_tray_icon(hwnd, shared);
                shared.active.store(ok, Ordering::SeqCst);
                return 0;
            }
            match msg {
                WM_TRAY_ICON => {
                    if shared.shutdown_requested.load(Ordering::SeqCst) {
                        return 0;
                    }
                    let ev = (lparam as u32) & 0xFFFF;
                    match ev {
                        WM_LBUTTONUP | WM_LBUTTONDBLCLK => {
                            shared.show_main_window();
                            shared.push_event(TrayEvent::Show);
                        }
                        WM_RBUTTONUP | WM_CONTEXTMENU => {
                            if !shared.menu_open.load(Ordering::SeqCst) {
                                show_context_menu(hwnd, shared);
                            }
                        }
                        _ => {}
                    }
                    return 0;
                }
                WM_TRAY_UPDATE_TIP => {
                    if !shared.shutdown_requested.load(Ordering::SeqCst) {
                        update_tray_tooltip(hwnd, shared);
                    }
                    return 0;
                }
                WM_TRAY_BALLOON => {
                    if !shared.shutdown_requested.load(Ordering::SeqCst) {
                        show_tray_balloon(hwnd, shared);
                    }
                    return 0;
                }
                WM_TRAY_QUIT => {
                    shared.active.store(false, Ordering::SeqCst);
                    remove_tray_icon(hwnd);
                    if shared.menu_open.load(Ordering::SeqCst) {
                        // EndMenu() terminates the active modal TrackPopupMenu loop on this thread;
                        // show_context_menu then observes shutdown_requested and destroys `hwnd`.
                        if EndMenu() == 0 {
                            let _ = PostMessageW(hwnd, WM_CANCELMODE, 0, 0);
                        }
                    } else {
                        let _ = DestroyWindow(hwnd);
                    }
                    return 0;
                }
                WM_DESTROY => {
                    let _ = SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
                    PostQuitMessage(0);
                    return 0;
                }
                _ => {}
            }
        }
        DefWindowProcW(hwnd, msg, wparam, lparam)
    }

    unsafe extern "system" fn enum_thread_windows_cb(hwnd: Hwnd, lparam: isize) -> i32 {
        if IsWindowVisible(hwnd) != 0 && GetWindow(hwnd, GW_OWNER).is_null() {
            let mut title_buf = [0u16; 128];
            let len = GetWindowTextW(hwnd, title_buf.as_mut_ptr(), title_buf.len() as i32);
            if len > 0 {
                let title = String::from_utf16_lossy(&title_buf[..len as usize]);
                if title.contains("SRAW Studio") {
                    let out = lparam as *mut isize;
                    if !out.is_null() {
                        *out = hwnd as isize;
                        return 0; // stop enumeration
                    }
                }
            }
        }
        1 // continue
    }

    pub struct TrayController {
        shared: Arc<TrayShared>,
        thread: Option<JoinHandle<()>>,
        last_synced_mount: Option<String>,
        balloon_shown_once: bool,
    }

    impl TrayController {
        pub fn new(egui_ctx: egui::Context) -> Self {
            let shared = Arc::new(TrayShared {
                egui_ctx,
                main_hwnd: AtomicIsize::new(0),
                tray_hwnd: AtomicIsize::new(0),
                active: AtomicBool::new(false),
                hidden: AtomicBool::new(false),
                force_exit: AtomicBool::new(false),
                shutdown_requested: AtomicBool::new(false),
                menu_open: AtomicBool::new(false),
                mounted_point: Mutex::new(None),
                pending_balloon: Mutex::new(None),
                events: Mutex::new(VecDeque::new()),
                taskbar_created_msg: std::sync::atomic::AtomicU32::new(0),
                icon_handle: AtomicIsize::new(0),
            });

            let bg_shared = Arc::clone(&shared);
            let handle = thread::Builder::new()
                .name("sraw-studio-tray".to_string())
                .spawn(move || run_tray_thread(bg_shared))
                .ok();

            Self {
                shared,
                thread: handle,
                last_synced_mount: None,
                balloon_shown_once: false,
            }
        }

        pub fn is_active(&self) -> bool {
            self.shared.active.load(Ordering::SeqCst)
        }

        pub fn is_hidden(&self) -> bool {
            self.shared.hidden.load(Ordering::SeqCst)
        }

        pub fn capture_main_hwnd_if_needed(&self) {
            if self.shared.main_hwnd.load(Ordering::Relaxed) != 0 {
                return;
            }
            let mut found: isize = 0;
            unsafe {
                let tid = GetCurrentThreadId();
                let _ = EnumThreadWindows(
                    tid,
                    enum_thread_windows_cb,
                    &mut found as *mut isize as isize,
                );
            }
            if found != 0 {
                self.shared.main_hwnd.store(found, Ordering::SeqCst);
            }
        }

        pub fn sync_mount_status(&mut self, mounted_point: Option<&str>) {
            let next = mounted_point.map(|s| s.to_string());
            if self.last_synced_mount == next {
                return;
            }
            self.last_synced_mount = next.clone();
            *self.shared.mounted_point.lock() = next;
            let tray_hwnd = self.shared.tray_hwnd.load(Ordering::SeqCst);
            if tray_hwnd != 0 {
                unsafe {
                    let _ = PostMessageW(tray_hwnd as Hwnd, WM_TRAY_UPDATE_TIP, 0, 0);
                }
            }
        }

        pub fn hide_main_window(&mut self, ctx: &egui::Context, show_hint_balloon: bool) {
            self.capture_main_hwnd_if_needed();
            self.shared.hidden.store(true, Ordering::SeqCst);
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
            let main_raw = self.shared.main_hwnd.load(Ordering::SeqCst);
            if main_raw != 0 {
                unsafe {
                    let _ = ShowWindow(main_raw as Hwnd, SW_HIDE);
                }
            }
            if show_hint_balloon && !self.balloon_shown_once {
                self.balloon_shown_once = true;
                let mp = self.shared.mounted_point.lock().clone();
                let body = match mp {
                    Some(m) => format!(
                        "虚拟盘 {} 保持后台挂载运行。点击托盘图标可恢复窗口，右键可卸载或退出。",
                        m
                    ),
                    None => "SRAW Studio 已最小化到系统托盘。点击托盘图标可随时恢复窗口。"
                        .to_string(),
                };
                self.show_balloon("SRAW Studio 已隐藏到托盘", &body);
            }
        }

        pub fn show_balloon(&self, title: &str, body: &str) {
            *self.shared.pending_balloon.lock() = Some((title.to_string(), body.to_string()));
            let tray_hwnd = self.shared.tray_hwnd.load(Ordering::SeqCst);
            if tray_hwnd != 0 {
                unsafe {
                    let _ = PostMessageW(tray_hwnd as Hwnd, WM_TRAY_BALLOON, 0, 0);
                }
            }
        }

        pub fn poll_event(&self) -> Option<TrayEvent> {
            self.shared.events.lock().pop_front()
        }

        pub fn is_force_exit(&self) -> bool {
            self.shared.force_exit.load(Ordering::SeqCst)
        }

        pub fn shutdown(&mut self) {
            self.shared.shutdown_requested.store(true, Ordering::SeqCst);
            self.shared.main_hwnd.store(0, Ordering::SeqCst);
            let tray_hwnd = self.shared.tray_hwnd.swap(0, Ordering::SeqCst);
            if tray_hwnd != 0 {
                unsafe {
                    if self.shared.menu_open.load(Ordering::SeqCst) {
                        let _ = PostMessageW(tray_hwnd as Hwnd, WM_CANCELMODE, 0, 0);
                    }
                    let _ = PostMessageW(tray_hwnd as Hwnd, WM_TRAY_QUIT, 0, 0);
                }
            }
            if let Some(handle) = self.thread.take() {
                let _ = handle.join();
            }
        }
    }

    impl Drop for TrayController {
        fn drop(&mut self) {
            self.shutdown();
        }
    }

    fn run_tray_thread(shared: Arc<TrayShared>) {
        unsafe {
            let hinst = GetModuleHandleW(std::ptr::null());
            let class_name = encode_wide_nul("SrawStudioTrayWindowClass");

            let wc = WndClassExW {
                cb_size: std::mem::size_of::<WndClassExW>() as u32,
                style: 0,
                lpfn_wnd_proc: Some(tray_wnd_proc),
                cb_cls_extra: 0,
                cb_wnd_extra: 0,
                h_instance: hinst,
                h_icon: std::ptr::null_mut(),
                h_cursor: std::ptr::null_mut(),
                hbr_background: std::ptr::null_mut(),
                lpsz_menu_name: std::ptr::null(),
                lpsz_class_name: class_name.as_ptr(),
                h_icon_sm: std::ptr::null_mut(),
            };
            let _ = RegisterClassExW(&wc);

            let hwnd = CreateWindowExW(
                0,
                class_name.as_ptr(),
                class_name.as_ptr(),
                0,
                0,
                0,
                0,
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                hinst,
                std::ptr::null(),
            );
            if hwnd.is_null() {
                return;
            }

            // Load embedded app icon resource ID 1 (from build.rs), fallback to IDI_APPLICATION.
            // LR_SHARED / LoadIconW icons are owned by Windows and must not be destroyed.
            let mut icon = LoadImageW(
                hinst,
                1usize as *const u16,
                IMAGE_ICON,
                0,
                0,
                LR_DEFAULTSIZE | LR_SHARED,
            ) as Hicon;
            if icon.is_null() {
                icon = LoadIconW(std::ptr::null_mut(), IDI_APPLICATION as *const u16);
            }
            shared.icon_handle.store(icon as isize, Ordering::SeqCst);

            let taskbar_msg_name = encode_wide_nul("TaskbarCreated");
            let taskbar_msg = RegisterWindowMessageW(taskbar_msg_name.as_ptr());
            shared
                .taskbar_created_msg
                .store(taskbar_msg, Ordering::Relaxed);

            // Attach Arc pointer to window userdata for the lifetime of the message loop.
            let raw_shared = Arc::into_raw(Arc::clone(&shared));
            let _ = SetWindowLongPtrW(hwnd, GWLP_USERDATA, raw_shared as isize);

            shared.tray_hwnd.store(hwnd as isize, Ordering::SeqCst);
            if shared.shutdown_requested.load(Ordering::SeqCst) {
                shared.tray_hwnd.store(0, Ordering::SeqCst);
                let _ = DestroyWindow(hwnd);
                drop(Arc::from_raw(raw_shared));
                return;
            }
            let added = add_tray_icon(hwnd, &shared);
            shared.active.store(added, Ordering::SeqCst);

            let mut msg: Msg = std::mem::zeroed();
            while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                let _ = TranslateMessage(&msg);
                let _ = DispatchMessageW(&msg);
            }

            shared.active.store(false, Ordering::SeqCst);
            shared.tray_hwnd.store(0, Ordering::SeqCst);
            drop(Arc::from_raw(raw_shared));
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod imp {
    use super::TrayEvent;
    use eframe::egui;

    pub struct TrayController;

    impl TrayController {
        pub fn new(_egui_ctx: egui::Context) -> Self {
            Self
        }

        pub fn is_active(&self) -> bool {
            false
        }

        #[allow(dead_code)]
        pub fn is_hidden(&self) -> bool {
            false
        }

        pub fn capture_main_hwnd_if_needed(&self) {}

        pub fn sync_mount_status(&mut self, _mounted_point: Option<&str>) {}

        pub fn hide_main_window(&mut self, _ctx: &egui::Context, _show_hint_balloon: bool) {}

        #[allow(dead_code)]
        pub fn show_balloon(&self, _title: &str, _body: &str) {}

        pub fn poll_event(&self) -> Option<TrayEvent> {
            None
        }

        pub fn is_force_exit(&self) -> bool {
            false
        }

        pub fn shutdown(&mut self) {}
    }
}

pub use imp::TrayController;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tooltip_reflects_mount_state() {
        assert_eq!(build_tooltip_text(None), "SRAW Studio — 未挂载虚拟盘");
        assert_eq!(build_tooltip_text(Some("")), "SRAW Studio — 未挂载虚拟盘");
        assert_eq!(
            build_tooltip_text(Some("S:")),
            "SRAW Studio — 已挂载 S:"
        );
    }

    #[cfg(target_os = "windows")]
    #[test]
    fn copy_wide_fixed_truncates_safely_with_nul() {
        let mut buf = [0xFFFFu16; 6];
        imp::copy_wide_fixed(&mut buf, "SRAW Studio 托盘");
        assert_eq!(buf[5], 0);
        let s = String::from_utf16_lossy(&buf[..5]);
        assert_eq!(s, "SRAW ");
    }
}
