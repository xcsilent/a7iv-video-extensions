use crate::hw_encode::configure_no_window;
use crate::live_photo::spawn_stderr_drain;
use crate::sraw::peek_sraw_header;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use parking_lot::Mutex;

#[derive(Debug, Clone)]
pub enum FuseRuntimeStatus {
    Ready(String),
    Missing { label: String, install_cmd: String },
}

#[derive(Debug, Clone)]
pub struct ClipLibraryItem {
    pub path: PathBuf,
    pub file_name: String,
    pub active_w: u32,
    pub active_h: u32,
    pub fps: f64,
    pub format_label: &'static str,
    #[allow(dead_code)]
    pub frame_count: u64,
    pub duration_str: String,
    pub has_wav: bool,
    pub has_gyro: bool,
}

pub struct VfsMountController {
    pub runtime_status: FuseRuntimeStatus,
    pub srawfs_bin: Option<PathBuf>,

    pub src_dir: Option<PathBuf>,
    pub mount_point: String,
    pub cache_mb: u32,
    pub threads: u32,
    pub prefetch: u32,
    pub show_advanced: bool,

    child: Option<Child>,
    #[cfg(target_os = "windows")]
    job_guard: Option<win_job::JobObjectGuard>,
    stderr_tail: Arc<Mutex<String>>,
    pub mounted_src: Option<PathBuf>,
    pub mounted_point: Option<String>,
    pub last_message: Option<(String, bool)>, // (text, is_error)

    /// External/orphan `srawfs` processes left behind by a prior crash or separate run.
    pub orphan_pids: Vec<u32>,
    /// Stale `SRAWFS` drive letters currently present while this instance is not mounted.
    pub orphan_drives: Vec<String>,

    pub benchmark_running: Arc<AtomicBool>,
    pub benchmark_result: Arc<Mutex<Option<String>>>,
}

impl VfsMountController {
    pub fn new() -> Self {
        let runtime_status = detect_fuse_runtime();
        let srawfs_bin = find_srawfs_binary();
        let default_mount = default_mount_point();

        let mut ctrl = Self {
            runtime_status,
            srawfs_bin,
            src_dir: None,
            mount_point: default_mount,
            cache_mb: 512,
            threads: 4,
            prefetch: 3,
            show_advanced: false,
            child: None,
            #[cfg(target_os = "windows")]
            job_guard: None,
            stderr_tail: Arc::new(Mutex::new(String::new())),
            mounted_src: None,
            mounted_point: None,
            last_message: None,
            orphan_pids: Vec::new(),
            orphan_drives: Vec::new(),
            benchmark_running: Arc::new(AtomicBool::new(false)),
            benchmark_result: Arc::new(Mutex::new(None)),
        };
        ctrl.refresh_orphan_mounts();
        ctrl
    }

    pub fn has_orphan_mounts(&self) -> bool {
        !self.is_mounted() && (!self.orphan_pids.is_empty() || !self.orphan_drives.is_empty())
    }

    pub fn refresh_orphan_mounts(&mut self) {
        let own_pid = self.child.as_ref().map(|c| c.id());
        self.orphan_pids = find_external_srawfs_pids(own_pid);
        self.orphan_drives = if self.is_mounted() {
            Vec::new()
        } else {
            find_srawfs_mounted_drives()
        };
    }

    pub fn force_cleanup_orphan_mounts(&mut self) -> String {
        let own_pid = self.child.as_ref().map(|c| c.id());
        let pids = find_external_srawfs_pids(own_pid);
        let mut killed = 0usize;
        for pid in pids {
            if terminate_pid(pid) {
                killed += 1;
            }
        }
        if killed > 0 {
            // Give WinFsp / OS briefly to release the drive letter
            thread::sleep(Duration::from_millis(250));
        }
        self.refresh_orphan_mounts();
        if !self.is_mounted() && Path::new(&format!("{}\\", self.mount_point)).exists() {
            self.mount_point = default_mount_point();
        }
        let msg = if killed > 0 && self.orphan_pids.is_empty() && self.orphan_drives.is_empty() {
            format!("已清理 {} 个残留挂载进程并释放虚拟盘", killed)
        } else if killed > 0 {
            format!(
                "已终止 {} 个残留 srawfs 进程（若盘符仍短暂显示，请关闭占用该盘的窗口）",
                killed
            )
        } else if !self.orphan_drives.is_empty() {
            format!(
                "检测到残留卷 {}，但未找到可终止的 srawfs 进程（可能需要管理员权限）",
                self.orphan_drives.join(", ")
            )
        } else {
            "未检测到残留的 srawfs 挂载进程".to_string()
        };
        let is_err = !self.orphan_pids.is_empty() || !self.orphan_drives.is_empty();
        self.last_message = Some((msg.clone(), is_err));
        msg
    }

    pub fn is_mounted(&self) -> bool {
        self.child.is_some()
    }

    pub fn is_runtime_ready(&self) -> bool {
        matches!(self.runtime_status, FuseRuntimeStatus::Ready(_))
    }

    pub fn poll(&mut self) {
        if let Some(child) = self.child.as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                let err_text = self.stderr_tail.lock().clone();
                self.child = None;
                #[cfg(target_os = "windows")]
                {
                    self.job_guard = None;
                }
                self.mounted_src = None;
                self.mounted_point = None;
                let msg = if err_text.trim().is_empty() {
                    format!("虚拟盘已断开 (exit: {})", status)
                } else {
                    let first_line = err_text.lines().next().unwrap_or("挂载退出");
                    format!("挂载退出: {}", first_line)
                };
                self.last_message = Some((msg, !status.success()));
                self.refresh_orphan_mounts();
            }
        }
    }

    pub fn mount(&mut self) -> Result<String, String> {
        if self.is_mounted() {
            return Ok(format!(
                "已挂载到 {}",
                self.mounted_point.as_deref().unwrap_or(&self.mount_point)
            ));
        }

        if let FuseRuntimeStatus::Missing { label, install_cmd } = &self.runtime_status {
            let msg = format!("{}，请先安装: {}", label, install_cmd);
            self.last_message = Some((msg.clone(), true));
            return Err(msg);
        }

        if self.srawfs_bin.is_none() {
            self.srawfs_bin = find_srawfs_binary();
        }
        let bin = self.srawfs_bin.clone().ok_or_else(|| {
            let m = "未找到 srawfs 可执行文件（请将 srawfs 放在程序同级目录或 ../srawfs/dist/）"
                .to_string();
            self.last_message = Some((m.clone(), true));
            m
        })?;

        let src = self.src_dir.clone().ok_or_else(|| {
            let m = "请先拖入 .SRAW 文件或选择素材文件夹".to_string();
            self.last_message = Some((m.clone(), true));
            m
        })?;

        let mp = self.mount_point.trim().to_string();
        if mp.is_empty() {
            let m = "请先设置有效的挂载点".to_string();
            self.last_message = Some((m.clone(), true));
            return Err(m);
        }

        #[cfg(not(target_os = "windows"))]
        {
            let _ = std::fs::create_dir_all(&mp);
        }

        let spawn_srawfs = |pass_parent_pid: bool| -> Result<(Child, Arc<Mutex<String>>), String> {
            let mut cmd = Command::new(&bin);
            cmd.arg("--src")
                .arg(&src)
                .arg("--mount")
                .arg(&mp)
                .arg("--cache-mb")
                .arg(self.cache_mb.to_string())
                .arg("--threads")
                .arg(self.threads.to_string())
                .arg("--prefetch")
                .arg(self.prefetch.to_string());
            if pass_parent_pid {
                cmd.arg("--parent-pid").arg(std::process::id().to_string());
            }
            cmd.stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::piped());

            configure_no_window(&mut cmd);

            let mut child = cmd
                .spawn()
                .map_err(|e| format!("启动 srawfs 失败: {}", e))?;
            let stderr_tail = spawn_stderr_drain(child.stderr.take());
            Ok((child, stderr_tail))
        };

        let (mut child, mut stderr_tail) = match spawn_srawfs(true) {
            Ok(v) => v,
            Err(m) => {
                self.last_message = Some((m.clone(), true));
                return Err(m);
            }
        };

        // Give srawfs a brief window to catch immediate mount/runtime failures
        thread::sleep(Duration::from_millis(320));
        if let Ok(Some(status)) = child.try_wait() {
            let err_text = stderr_tail.lock().clone();
            // Backward compatibility if an older srawfs binary does not accept --parent-pid
            if err_text.contains("Unknown option: --parent-pid") {
                match spawn_srawfs(false) {
                    Ok((c2, s2)) => {
                        child = c2;
                        stderr_tail = s2;
                        thread::sleep(Duration::from_millis(320));
                        if let Ok(Some(status2)) = child.try_wait() {
                            let err2 = stderr_tail.lock().clone();
                            let detail = err2
                                .lines()
                                .find(|l| !l.trim().is_empty())
                                .unwrap_or("请检查盘符是否已被占用或权限设置");
                            let m = format!("挂载失败 ({}): {}", status2, detail);
                            self.refresh_orphan_mounts();
                            self.last_message = Some((m.clone(), true));
                            return Err(m);
                        }
                    }
                    Err(m) => {
                        self.last_message = Some((m.clone(), true));
                        return Err(m);
                    }
                }
            } else {
                let detail = err_text
                    .lines()
                    .find(|l| !l.trim().is_empty())
                    .unwrap_or("请检查盘符是否已被占用或权限设置");
                let m = format!("挂载失败 ({}): {}", status, detail);
                self.refresh_orphan_mounts();
                self.last_message = Some((m.clone(), true));
                return Err(m);
            }
        }

        // Bind srawfs to a Windows Job Object with KILL_ON_JOB_CLOSE so that even a hard crash
        // (0xC0000005 / panic=abort / Task Manager kill) automatically terminates srawfs & unmounts.
        #[cfg(target_os = "windows")]
        {
            self.job_guard = win_job::JobObjectGuard::attach(&child);
        }

        self.stderr_tail = stderr_tail;
        self.child = Some(child);
        self.mounted_src = Some(src);
        self.mounted_point = Some(mp.clone());
        self.orphan_pids.clear();
        self.orphan_drives.clear();
        let ok = format!("已将 DNG 虚拟盘挂载至 {}", mp);
        self.last_message = Some((ok.clone(), false));
        Ok(ok)
    }

    pub fn unmount(&mut self) -> String {
        let mp = self.mounted_point.take();
        self.mounted_src = None;

        if let Some(mut child) = self.child.take() {
            #[allow(unused_mut)]
            let mut umount_warn: Option<String> = None;
            #[cfg(target_os = "windows")]
            {
                let _ = child.kill();
                let _ = child.wait();
                self.job_guard = None;
            }
            #[cfg(not(target_os = "windows"))]
            {
                if let Some(ref m) = mp {
                    #[cfg(target_os = "macos")]
                    let ok = Command::new("umount").arg(m).status().is_ok_and(|s| s.success());
                    #[cfg(target_os = "linux")]
                    let ok = Command::new("fusermount3")
                        .args(["-u", m])
                        .status()
                        .is_ok_and(|s| s.success())
                        || Command::new("fusermount")
                            .args(["-u", m])
                            .status()
                            .is_ok_and(|s| s.success())
                        || Command::new("umount")
                            .arg(m)
                            .status()
                            .is_ok_and(|s| s.success());
                    if !ok {
                        umount_warn = Some("（部分程序可能仍占用挂载点）".to_string());
                    }
                }
                // Give srawfs up to 600 ms to exit cleanly after unmount before SIGKILL
                let mut exited = false;
                for _ in 0..12 {
                    if child.try_wait().ok().flatten().is_some() {
                        exited = true;
                        break;
                    }
                    thread::sleep(Duration::from_millis(50));
                }
                if !exited {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
            let msg = format!(
                "已卸载虚拟盘 {}{}",
                mp.as_deref().unwrap_or(&self.mount_point),
                umount_warn.as_deref().unwrap_or("")
            );
            self.last_message = Some((msg.clone(), umount_warn.is_some()));
            msg
        } else {
            "当前未挂载".to_string()
        }
    }

    pub fn run_benchmark_async(&mut self) {
        if self.benchmark_running.load(Ordering::Relaxed) {
            return;
        }
        let Some(bin) = self.srawfs_bin.clone().or_else(find_srawfs_binary) else {
            self.last_message = Some(("未找到 srawfs 可执行文件".to_string(), true));
            return;
        };
        let Some(src) = self.src_dir.clone() else {
            self.last_message = Some(("请先选择素材目录再运行测速".to_string(), true));
            return;
        };

        self.srawfs_bin = Some(bin.clone());
        self.benchmark_running.store(true, Ordering::Relaxed);
        *self.benchmark_result.lock() = Some("测速中...".to_string());

        let running = Arc::clone(&self.benchmark_running);
        let result = Arc::clone(&self.benchmark_result);
        let threads = self.threads;
        let prefetch = self.prefetch;

        thread::spawn(move || {
            let mut cmd = Command::new(&bin);
            cmd.arg("--src")
                .arg(&src)
                .arg("--benchmark")
                .arg("20")
                .arg("--threads")
                .arg(threads.to_string())
                .arg("--prefetch")
                .arg(prefetch.to_string());

            configure_no_window(&mut cmd);

            let out_str = match cmd.output() {
                Ok(out) => {
                    let stdout = String::from_utf8_lossy(&out.stdout);
                    if let Some(line) = stdout.lines().find(|l| l.contains("[benchmark] Done:")) {
                        if let Some(paren_start) = line.find('(') {
                            line[paren_start + 1..].trim_end_matches(')').to_string()
                        } else {
                            line.to_string()
                        }
                    } else if out.status.success() {
                        "测速完成".to_string()
                    } else {
                        "测速失败（目录无有效 SRAW）".to_string()
                    }
                }
                Err(e) => format!("测速启动失败: {}", e),
            };
            *result.lock() = Some(out_str);
            running.store(false, Ordering::Relaxed);
        });
    }
}

impl Drop for VfsMountController {
    fn drop(&mut self) {
        if self.is_mounted() {
            let _ = self.unmount();
        }
    }
}

pub fn open_in_file_manager(path: &str) {
    #[cfg(target_os = "windows")]
    {
        let target = if path.len() == 2 && path.ends_with(':') {
            format!("{}\\", path)
        } else {
            path.to_string()
        };
        let _ = Command::new("explorer").arg(target).spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = Command::new("open").arg(path).spawn();
    }
    #[cfg(target_os = "linux")]
    {
        let _ = Command::new("xdg-open").arg(path).spawn();
    }
}

#[cfg(target_os = "windows")]
pub fn available_drive_letters() -> Vec<String> {
    #[cfg(target_os = "windows")]
    {
        let mut out = Vec::new();
        for ch in ['Z', 'Y', 'X', 'W', 'V', 'U', 'T', 'S', 'R', 'M'] {
            out.push(format!("{}:", ch));
        }
        out
    }
    #[cfg(not(target_os = "windows"))]
    {
        vec![default_mount_point()]
    }
}

fn default_mount_point() -> String {
    #[cfg(target_os = "windows")]
    {
        for ch in ['Z', 'Y', 'X', 'W', 'V', 'S', 'M'] {
            let p = format!("{}:\\", ch);
            if !Path::new(&p).exists() {
                return format!("{}:", ch);
            }
        }
        "Z:".to_string()
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            return format!("{}/SRAW_DNG", home);
        }
        "/tmp/sraw_dng".to_string()
    }
    #[cfg(target_os = "linux")]
    {
        "/tmp/sraw_dng".to_string()
    }
}

pub fn detect_fuse_runtime() -> FuseRuntimeStatus {
    #[cfg(target_os = "windows")]
    {
        let candidates = [
            r"C:\Program Files (x86)\WinFsp\bin\winfsp-x64.dll",
            r"C:\Program Files\WinFsp\bin\winfsp-x64.dll",
        ];
        if candidates.iter().any(|p| Path::new(p).exists()) {
            return FuseRuntimeStatus::Ready("WinFsp 就绪".to_string());
        }
        if let Ok(path_env) = std::env::var("PATH") {
            for dir in path_env.split(';') {
                let d = dir.trim();
                if d.is_empty() || d == "." {
                    continue;
                }
                if Path::new(d).join("winfsp-x64.dll").exists() {
                    return FuseRuntimeStatus::Ready("WinFsp 就绪".to_string());
                }
            }
        }
        FuseRuntimeStatus::Missing {
            label: "未检测到 WinFsp".to_string(),
            install_cmd: "winget install WinFsp.WinFsp".to_string(),
        }
    }
    #[cfg(target_os = "macos")]
    {
        let fuset = [
            "/usr/local/lib/libfuse-t.dylib",
            "/opt/homebrew/lib/libfuse-t.dylib",
        ];
        if fuset.iter().any(|p| Path::new(p).exists()) {
            return FuseRuntimeStatus::Ready("FUSE-T 就绪".to_string());
        }
        let macfuse = [
            "/usr/local/lib/libfuse.2.dylib",
            "/opt/homebrew/lib/libfuse.2.dylib",
            "/Library/Frameworks/macFUSE.framework/Versions/A/Libraries/libfuse.2.dylib",
        ];
        if macfuse.iter().any(|p| Path::new(p).exists()) {
            return FuseRuntimeStatus::Ready("macFUSE 就绪".to_string());
        }
        FuseRuntimeStatus::Missing {
            label: "未检测到 FUSE-T / macFUSE".to_string(),
            install_cmd: "brew tap macos-fuse-t/homebrew-cask && brew install fuse-t".to_string(),
        }
    }
    #[cfg(target_os = "linux")]
    {
        let libs = [
            "/lib/x86_64-linux-gnu/libfuse.so.2",
            "/usr/lib/x86_64-linux-gnu/libfuse.so.2",
            "/usr/lib64/libfuse.so.2",
            "/usr/lib/libfuse.so.2",
        ];
        if libs.iter().any(|p| Path::new(p).exists()) {
            return FuseRuntimeStatus::Ready("libfuse2 就绪".to_string());
        }
        FuseRuntimeStatus::Missing {
            label: "未检测到 libfuse2".to_string(),
            install_cmd: "sudo apt install libfuse2".to_string(),
        }
    }
}

pub fn find_srawfs_binary() -> Option<PathBuf> {
    #[cfg(target_os = "windows")]
    let (bin_name, dist_sub) = ("srawfs.exe", "windows-x64");
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    let (bin_name, dist_sub) = ("srawfs", "macos-arm64");
    #[cfg(all(target_os = "macos", target_arch = "x86_64"))]
    let (bin_name, dist_sub) = ("srawfs", "macos-x64");
    #[cfg(target_os = "linux")]
    let (bin_name, dist_sub) = ("srawfs", "linux-x64");

    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join(bin_name));
            candidates.push(dir.join("srawfs").join("dist").join(dist_sub).join(bin_name));
            if let Some(parent) = dir.parent() {
                candidates.push(parent.join("srawfs").join("dist").join(dist_sub).join(bin_name));
                candidates.push(parent.join("dist").join(dist_sub).join(bin_name));
            }
        }
    }

    candidates.into_iter().find(|p| p.is_file())
}

/// Fast O(1) header-only scan of all *.SRAW files in a folder for the left Clip Library.
pub fn scan_clip_library(dir: &Path) -> Vec<ClipLibraryItem> {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut paths: Vec<PathBuf> = rd
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .map(|e| e.to_string_lossy().eq_ignore_ascii_case("sraw"))
                    .unwrap_or(false)
        })
        .collect();
    paths.sort();

    let mut out = Vec::with_capacity(paths.len());
    for p in paths {
        if let Some(item) = peek_sraw_clip_header(&p) {
            out.push(item);
        }
    }
    out
}

fn peek_sraw_clip_header(path: &Path) -> Option<ClipLibraryItem> {
    let peek = peek_sraw_header(path)?;
    let total_secs = if peek.fps > 0.0 {
        (peek.frame_count as f64 / peek.fps).round() as u64
    } else {
        0
    };
    let duration_str = format!("{:02}:{:02}", total_secs / 60, total_secs % 60);

    let stem = path.file_stem()?.to_string_lossy();
    let parent = path.parent()?;
    let has_wav = parent.join(format!("{}.WAV", stem)).is_file()
        || parent.join(format!("{}.wav", stem)).is_file();

    Some(ClipLibraryItem {
        file_name: path.file_name()?.to_string_lossy().to_string(),
        path: path.to_path_buf(),
        active_w: peek.active_w,
        active_h: peek.active_h,
        fps: peek.fps,
        format_label: peek.format_label,
        frame_count: peek.frame_count,
        duration_str,
        has_wav,
        has_gyro: peek.has_gyro,
    })
}

// ---------------------------------------------------------------------------
// Crash-Proof Process Ownership (Win32 Job Object) & Orphan Mount Recovery
// ---------------------------------------------------------------------------

#[cfg(target_os = "windows")]
mod win_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    #[repr(C)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        _pad0: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        _pad1: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    struct JobObjectExtendedLimitInformation {
        basic: JobObjectBasicLimitInformation,
        io_info: [u64; 6],
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[cfg(target_pointer_width = "64")]
    const _: () = assert!(std::mem::size_of::<JobObjectExtendedLimitInformation>() == 144);

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    extern "system" {
        fn CreateJobObjectW(attrs: *const c_void, name: *const u16) -> *mut c_void;
        fn SetInformationJobObject(
            job: *mut c_void,
            info_class: u32,
            info: *const c_void,
            info_len: u32,
        ) -> i32;
        fn AssignProcessToJobObject(job: *mut c_void, process: *mut c_void) -> i32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }

    pub struct JobObjectGuard(*mut c_void);

    // Win32 job HANDLE is safe to hold inside VfsMountController.
    unsafe impl Send for JobObjectGuard {}

    impl JobObjectGuard {
        pub fn attach(child: &Child) -> Option<Self> {
            unsafe {
                let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if job.is_null() {
                    return None;
                }
                let mut info: JobObjectExtendedLimitInformation = std::mem::zeroed();
                info.basic.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok_set = SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    &info as *const _ as *const c_void,
                    std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
                );
                if ok_set == 0 {
                    let _ = CloseHandle(job);
                    return None;
                }
                let proc_handle = child.as_raw_handle();
                let ok_assign = AssignProcessToJobObject(job, proc_handle);
                if ok_assign == 0 {
                    let _ = CloseHandle(job);
                    return None;
                }
                Some(Self(job))
            }
        }
    }

    impl Drop for JobObjectGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    let _ = CloseHandle(self.0);
                }
                self.0 = std::ptr::null_mut();
            }
        }
    }
}

#[cfg(target_os = "windows")]
fn find_external_srawfs_pids(own_pid: Option<u32>) -> Vec<u32> {
    use std::ffi::c_void;

    #[repr(C)]
    struct ProcessEntry32W {
        dw_size: u32,
        cnt_usage: u32,
        th32_process_id: u32,
        #[cfg(target_pointer_width = "64")]
        _pad0: u32,
        th32_default_heap_id: usize,
        th32_module_id: u32,
        cnt_threads: u32,
        th32_parent_process_id: u32,
        pc_pri_class_base: i32,
        dw_flags: u32,
        sz_exe_file: [u16; 260],
    }

    #[cfg(target_pointer_width = "64")]
    const _: () = assert!(std::mem::size_of::<ProcessEntry32W>() == 568);

    const TH32CS_SNAPPROCESS: u32 = 0x0000_0002;
    const INVALID_HANDLE_VALUE: *mut c_void = (-1isize) as *mut c_void;

    extern "system" {
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> *mut c_void;
        fn Process32FirstW(snap: *mut c_void, entry: *mut ProcessEntry32W) -> i32;
        fn Process32NextW(snap: *mut c_void, entry: *mut ProcessEntry32W) -> i32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }

    let mut out = Vec::new();
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap.is_null() || snap == INVALID_HANDLE_VALUE {
            return out;
        }
        let mut ent: ProcessEntry32W = std::mem::zeroed();
        ent.dw_size = std::mem::size_of::<ProcessEntry32W>() as u32;
        if Process32FirstW(snap, &mut ent) != 0 {
            loop {
                let end = ent
                    .sz_exe_file
                    .iter()
                    .position(|&c| c == 0)
                    .unwrap_or(ent.sz_exe_file.len());
                let name = String::from_utf16_lossy(&ent.sz_exe_file[..end]);
                if name.eq_ignore_ascii_case("srawfs.exe")
                    && own_pid != Some(ent.th32_process_id)
                {
                    out.push(ent.th32_process_id);
                }
                if Process32NextW(snap, &mut ent) == 0 {
                    break;
                }
            }
        }
        let _ = CloseHandle(snap);
    }
    out
}

#[cfg(not(target_os = "windows"))]
fn find_external_srawfs_pids(_own_pid: Option<u32>) -> Vec<u32> {
    Vec::new()
}

#[cfg(target_os = "windows")]
fn find_srawfs_mounted_drives() -> Vec<String> {
    extern "system" {
        fn GetVolumeInformationW(
            root_path: *const u16,
            vol_name_buf: *mut u16,
            vol_name_size: u32,
            serial: *mut u32,
            max_comp_len: *mut u32,
            fs_flags: *mut u32,
            fs_name_buf: *mut u16,
            fs_name_size: u32,
        ) -> i32;
    }

    let mut out = Vec::new();
    for ch in b'D'..=b'Z' {
        let letter = ch as char;
        let root = format!("{}:\\", letter);
        if !Path::new(&root).exists() {
            continue;
        }
        let wide_root: Vec<u16> = root.encode_utf16().chain(std::iter::once(0)).collect();
        let mut vol_buf = [0u16; 128];
        let mut fs_buf = [0u16; 64];
        let ok = unsafe {
            GetVolumeInformationW(
                wide_root.as_ptr(),
                vol_buf.as_mut_ptr(),
                vol_buf.len() as u32,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                fs_buf.as_mut_ptr(),
                fs_buf.len() as u32,
            )
        };
        if ok != 0 {
            let v_end = vol_buf.iter().position(|&c| c == 0).unwrap_or(vol_buf.len());
            let vol = String::from_utf16_lossy(&vol_buf[..v_end]);
            let f_end = fs_buf.iter().position(|&c| c == 0).unwrap_or(fs_buf.len());
            let fs = String::from_utf16_lossy(&fs_buf[..f_end]);
            if vol.eq_ignore_ascii_case("SRAWFS") || fs.to_ascii_uppercase().contains("FUSE") {
                out.push(format!("{}:", letter));
            }
        }
    }
    out
}

#[cfg(not(target_os = "windows"))]
fn find_srawfs_mounted_drives() -> Vec<String> {
    Vec::new()
}

#[cfg(target_os = "windows")]
fn terminate_pid(pid: u32) -> bool {
    use std::ffi::c_void;
    const PROCESS_TERMINATE: u32 = 0x0001;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
        fn TerminateProcess(handle: *mut c_void, exit_code: u32) -> i32;
        fn WaitForSingleObject(handle: *mut c_void, ms: u32) -> u32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }
    unsafe {
        let h = OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, 0, pid);
        if h.is_null() {
            return false;
        }
        let ok = TerminateProcess(h, 0) != 0;
        if ok {
            let _ = WaitForSingleObject(h, 2000);
        }
        let _ = CloseHandle(h);
        ok
    }
}

#[cfg(not(target_os = "windows"))]
fn terminate_pid(_pid: u32) -> bool {
    false
}
