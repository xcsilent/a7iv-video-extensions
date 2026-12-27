package com.a7iv.usbtool

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbManager
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.core.content.ContextCompat
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.a7iv.usbtool.core.VersionBcd
import com.a7iv.usbtool.ui.BackupDestination
import com.a7iv.usbtool.ui.MainUiState
import com.a7iv.usbtool.ui.MainViewModel
import com.a7iv.usbtool.worker.PartitionInfo
import java.io.File

class MainActivity : ComponentActivity() {

    private val vm: MainViewModel by viewModels()

    private val usbAttachReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action == UsbManager.ACTION_USB_DEVICE_DETACHED) {
                vm.onUsbDetached()
            } else {
                vm.refreshUsbDevices()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val filter = IntentFilter().apply {
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        }
        ContextCompat.registerReceiver(
            this,
            usbAttachReceiver,
            filter,
            ContextCompat.RECEIVER_NOT_EXPORTED
        )

        setContent {
            MaterialTheme(colorScheme = dynamicOrDefaultScheme()) {
                Surface(modifier = Modifier.fillMaxSize()) {
                    A7IVToolApp(vm)
                }
            }
        }
    }

    override fun onDestroy() {
        try {
            unregisterReceiver(usbAttachReceiver)
        } catch (_: Throwable) {
        }
        super.onDestroy()
    }
}

@Composable
private fun dynamicOrDefaultScheme(): ColorScheme = lightColorScheme()

private fun resolveDisplayName(context: Context, uri: Uri): String {
    context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
        if (c.moveToFirst()) {
            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (idx >= 0) return c.getString(idx) ?: uri.lastPathSegment ?: "file"
        }
    }
    return uri.lastPathSegment ?: "file"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun A7IVToolApp(vm: MainViewModel) {
    val state by vm.state.collectAsState()
    var selectedTab by remember { mutableIntStateOf(0) }
    val context = LocalContext.current

    // SAF launchers (use rememberSaveable so state survives Activity recreation while picker is open)
    var pendingUsbBackupPart by rememberSaveable { mutableStateOf<String?>(null) }
    val usbBackupLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("application/octet-stream")
    ) { uri ->
        val part = pendingUsbBackupPart
        pendingUsbBackupPart = null
        if (uri != null && part != null) {
            vm.backupPartitionToPhoneUri(part, uri)
        }
    }

    val pemPickerLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            vm.selectCustomPemUri(uri, resolveDisplayName(context, uri))
        }
    }

    val restorePickerLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            vm.prepareRestorePlanFromUri(uri, resolveDisplayName(context, uri))
        }
    }

    var pendingExportFilePath by rememberSaveable { mutableStateOf<String?>(null) }
    val exportBackupLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("application/octet-stream")
    ) { uri ->
        val path = pendingExportFilePath
        pendingExportFilePath = null
        if (uri != null && path != null) {
            vm.exportLocalBackupToUri(File(path), uri)
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("A7IV USB 维护工具 v0.21", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                        Text(
                            "ILCE-7M4 6.02 基线 · 分区备份 / 版本 / 校验器",
                            fontSize = 11.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                },
                actions = {
                    IconButton(onClick = { vm.refreshUsbDevices() }, enabled = !state.busy) {
                        Icon(Icons.Default.Refresh, contentDescription = "刷新 USB")
                    }
                }
            )
        },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = selectedTab == 0,
                    onClick = { selectedTab = 0 },
                    icon = { Icon(Icons.Default.Storage, contentDescription = null) },
                    label = { Text("分区备份") }
                )
                NavigationBarItem(
                    selected = selectedTab == 1,
                    onClick = { selectedTab = 1 },
                    icon = { Icon(Icons.Default.Tag, contentDescription = null) },
                    label = { Text("版本号") }
                )
                NavigationBarItem(
                    selected = selectedTab == 2,
                    onClick = { selectedTab = 2 },
                    icon = { Icon(Icons.Default.VerifiedUser, contentDescription = null) },
                    label = { Text("校验器") }
                )
                NavigationBarItem(
                    selected = selectedTab == 3,
                    onClick = { selectedTab = 3 },
                    icon = { Icon(Icons.Default.Terminal, contentDescription = null) },
                    label = { Text("日志/备份") }
                )
            }
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 12.dp)
        ) {
            ConnectionCard(state = state, onConnect = { vm.connectCamera() }, onDisconnect = { vm.disconnectCamera() })

            if (state.busy) {
                Spacer(Modifier.height(8.dp))
                BusyProgressCard(state.busyTitle, state.busyDetail, state.progress)
            }

            state.lastError?.let { err ->
                Spacer(Modifier.height(8.dp))
                BannerCard(text = err, isError = true, onDismiss = { vm.clearBanner() })
            }
            state.lastMessage?.let { msg ->
                Spacer(Modifier.height(8.dp))
                BannerCard(text = msg, isError = false, onDismiss = { vm.clearBanner() })
            }

            Spacer(Modifier.height(8.dp))

            Box(modifier = Modifier.weight(1f)) {
                when (selectedTab) {
                    0 -> PartitionBackupTab(
                        state = state,
                        vm = vm,
                        onBackupToSd = { vm.backupPartitionToSd(it) },
                        onBackupKeyToSd = { vm.backupKeyPartitionsToSd() },
                        onBackupToPhone = { partName ->
                            pendingUsbBackupPart = partName
                            usbBackupLauncher.launch("${partName}_a7iv.bin")
                        },
                    )
                    1 -> VersionTab(
                        state = state,
                        onApplyVersion = { vm.modifyDat4Version(it) },
                    )
                    2 -> VerifierTab(
                        state = state,
                        onInspectP1 = { vm.inspectCameraP1() },
                        onPickCustomPem = { pemPickerLauncher.launch(arrayOf("*/*")) },
                        onApplyCustomKey = { vm.prepareCustomKeyPlan() },
                        onApplyFullBypass = { vm.prepareBypassPlan() },
                        onPickRestoreFile = { restorePickerLauncher.launch(arrayOf("*/*")) },
                    )
                    3 -> LogsAndBackupsTab(
                        state = state,
                        vm = vm,
                        onExportBackup = { file ->
                            pendingExportFilePath = file.absolutePath
                            exportBackupLauncher.launch(file.name)
                        }
                    )
                }
            }
        }
    }

    // Explicit double confirmation dialog before writing /dev/cnflasha1
    state.pendingP1Confirm?.let { pending ->
        val plan = pending.plan
        AlertDialog(
            onDismissRequest = { vm.dismissP1Confirm() },
            title = { Text("确认写入 /dev/cnflasha1 (p1)") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("操作模式：${plan.modeLabel}", fontWeight = FontWeight.SemiBold)
                    Text("修改前状态：${plan.beforeReport.trustState.label}")
                    Text("修改后状态：${plan.afterReport.trustState.label}")
                    Text("目标公钥指纹：${plan.afterReport.keyDerSha256.take(24)}...", fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                    Text("差异窗口：${plan.windows.size} 个（变更 ${plan.changedBytes} 字节）")
                    Text("已自动备份原 p1 至：${pending.backupFile.name}", fontSize = 12.sp)
                    HorizontalDivider()
                    Text(
                        "请确保相机原厂电池电量充足，写入及独立回读校验完成前切勿拔线或断电！失败将自动回滚。",
                        color = MaterialTheme.colorScheme.error,
                        fontSize = 12.sp
                    )
                }
            },
            confirmButton = {
                Button(onClick = { vm.executePendingP1Plan() }) {
                    Text("确认写入并回读")
                }
            },
            dismissButton = {
                TextButton(onClick = { vm.dismissP1Confirm() }) {
                    Text("取消")
                }
            }
        )
    }
}

@Composable
private fun ConnectionCard(
    state: MainUiState,
    onConnect: () -> Unit,
    onDisconnect: () -> Unit,
) {
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    val statusText = when {
                        state.connected -> "已连接服务模式 (${state.serviceVidPid})"
                        state.detectedDevices.isNotEmpty() -> {
                            val d = state.detectedDevices.first()
                            "检测到相机 ${d.vidPid} (${if (d.isServiceMode) "服务模式" else "MSC 海量存储"})"
                        }
                        else -> "未检测到相机（请接 OTG 线并选 MSC 模式）"
                    }
                    Text(
                        statusText,
                        fontWeight = FontWeight.Bold,
                        color = if (state.connected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface
                    )
                    state.workerStatus?.let { ws ->
                        Text(
                            "版本: ${ws.dat4Version ?: "未知"} (${ws.dat4Hex ?: "--"})  ·  p1: ${if (ws.p1Mounted) "已挂载" else "未挂载"}  ·  EUID=${ws.euid}",
                            fontSize = 12.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                if (state.connected) {
                    OutlinedButton(onClick = onDisconnect, enabled = !state.busy) {
                        Text("断开")
                    }
                } else {
                    Button(onClick = onConnect, enabled = !state.busy) {
                        Text("连接相机")
                    }
                }
            }
        }
    }
}

@Composable
private fun BusyProgressCard(title: String, detail: String, progress: Float?) {
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(title, fontWeight = FontWeight.Bold, fontSize = 14.sp)
            Text(detail, fontSize = 12.sp)
            if (progress != null) {
                LinearProgressIndicator(progress = { progress.coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth())
            } else {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            }
        }
    }
}

@Composable
private fun BannerCard(text: String, isError: Boolean, onDismiss: () -> Unit) {
    val bg = if (isError) MaterialTheme.colorScheme.errorContainer else MaterialTheme.colorScheme.primaryContainer
    val fg = if (isError) MaterialTheme.colorScheme.onErrorContainer else MaterialTheme.colorScheme.onPrimaryContainer
    Card(colors = CardDefaults.cardColors(containerColor = bg), modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.padding(10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(text, color = fg, fontSize = 12.sp, modifier = Modifier.weight(1f))
            IconButton(onClick = onDismiss) {
                Icon(Icons.Default.Close, contentDescription = "关闭", tint = fg)
            }
        }
    }
}

@Composable
private fun PartitionBackupTab(
    state: MainUiState,
    vm: MainViewModel,
    onBackupToSd: (String) -> Unit,
    onBackupKeyToSd: () -> Unit,
    onBackupToPhone: (String) -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // Destination selector
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            FilterChip(
                selected = state.backupDestination == BackupDestination.SD_CARD,
                onClick = { vm.setBackupDestination(BackupDestination.SD_CARD) },
                label = { Text("直写相机 SD 卡（极速）") },
                modifier = Modifier.weight(1f)
            )
            FilterChip(
                selected = state.backupDestination == BackupDestination.PHONE_USB,
                onClick = { vm.setBackupDestination(BackupDestination.PHONE_USB) },
                label = { Text("USB 读回存手机") },
                modifier = Modifier.weight(1f)
            )
        }

        if (state.backupDestination == BackupDestination.SD_CARD) {
            Text(
                "Flash -> SD 卡机身内直写，USB 仅负责命令分发与进度轮询；备份保存于 SD 卡 /A7IV_BACKUP/<分区>.bin 及 .sha256。",
                fontSize = 12.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            Button(
                onClick = onBackupKeyToSd,
                enabled = state.connected && !state.busy && state.partitions.isNotEmpty(),
                modifier = Modifier.fillMaxWidth()
            ) {
                Icon(Icons.Default.SdStorage, contentDescription = null)
                Spacer(Modifier.width(6.dp))
                Text("一键备份关键分区到 SD 卡 (p1 + p2 + p8)")
            }
        } else {
            Text(
                "通过 USB 分块读回并保存到手机指定路径，完成后与相机实时 SHA-256 交叉校验。",
                fontSize = 12.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }

        if (!state.connected) {
            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("连接相机后将自动枚举 eMMC 完整分区表", color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else {
            LazyColumn(verticalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxSize()) {
                items(state.partitions, key = { it.name }) { part ->
                    PartitionRow(
                        part = part,
                        sizeText = vm.formatBytes(part.sizeBytes),
                        enabled = !state.busy,
                        toSd = state.backupDestination == BackupDestination.SD_CARD,
                        onBackup = {
                            if (state.backupDestination == BackupDestination.SD_CARD) {
                                onBackupToSd(part.name)
                            } else {
                                onBackupToPhone(part.name)
                            }
                        }
                    )
                }
            }
        }
    }
}

@Composable
private fun PartitionRow(
    part: PartitionInfo,
    sizeText: String,
    enabled: Boolean,
    toSd: Boolean,
    onBackup: () -> Unit,
) {
    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.padding(10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text("${part.name}  ($sizeText)", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                Text(part.description, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                val mountInfo = if (part.mountPoint != null) {
                    "已挂载: ${part.mountPoint} (${if (part.mountReadWrite) "rw" else "ro"})"
                } else {
                    "未挂载 (${part.major}:${part.minor})"
                }
                Text(mountInfo, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            FilledTonalButton(onClick = onBackup, enabled = enabled) {
                Text(if (toSd) "存 SD" else "读回")
            }
        }
    }
}

@Composable
private fun VersionTab(
    state: MainUiState,
    onApplyVersion: (String) -> Unit,
) {
    var inputVersion by remember { mutableStateOf("6.01") }
    var showConfirm by remember { mutableStateOf(false) }

    val encodedPreview = remember(inputVersion) {
        try {
            VersionBcd.toHex(VersionBcd.encode(inputVersion))
        } catch (_: Throwable) {
            null
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        OutlinedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("当前机身报告版本 (/setting/updater/dat4)", fontWeight = FontWeight.Bold)
                Text(
                    state.workerStatus?.let { "${it.dat4Version ?: "未读到"}   (BCD: ${it.dat4Hex ?: "--"})" }
                        ?: "未连接相机",
                    fontSize = 20.sp,
                    fontFamily = FontFamily.Monospace,
                    color = MaterialTheme.colorScheme.primary
                )
                Text(
                    "通过 VFAT 临时文件 + fsync + 原子 rename 安全修改 /setting/updater/dat4，绝不裸写已挂载的 /dev/nflasha2，重启后生效。",
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }

        OutlinedTextField(
            value = inputVersion,
            onValueChange = { inputVersion = it },
            label = { Text("目标版本号 (X.YY)") },
            supportingText = {
                Text(
                    if (encodedPreview != null) "BCD 编码预览: $encodedPreview" else "格式错误，请输入如 6.01、6.02、0.00"
                )
            },
            isError = encodedPreview == null,
            singleLine = true,
            modifier = Modifier.fillMaxWidth()
        )

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf("6.01", "6.02", "0.00").forEach { preset ->
                AssistChip(onClick = { inputVersion = preset }, label = { Text(preset) })
            }
        }

        Button(
            onClick = { showConfirm = true },
            enabled = state.connected && !state.busy && encodedPreview != null,
            modifier = Modifier.fillMaxWidth()
        ) {
            Text("修改版本号为 $inputVersion")
        }
    }

    if (showConfirm) {
        AlertDialog(
            onDismissRequest = { showConfirm = false },
            title = { Text("确认修改机身版本号") },
            text = {
                Text(
                    "将 /setting/updater/dat4 从 ${state.workerStatus?.dat4Version ?: "?"} 修改为 $inputVersion (BCD: $encodedPreview)？\n" +
                        "修改前会自动在手机本地保存 dat4.orig 备份。"
                )
            },
            confirmButton = {
                Button(onClick = {
                    showConfirm = false
                    onApplyVersion(inputVersion.trim())
                }) { Text("确认写入") }
            },
            dismissButton = {
                TextButton(onClick = { showConfirm = false }) { Text("取消") }
            }
        )
    }
}

@Composable
private fun VerifierTab(
    state: MainUiState,
    onInspectP1: () -> Unit,
    onPickCustomPem: () -> Unit,
    onApplyCustomKey: () -> Unit,
    onApplyFullBypass: () -> Unit,
    onPickRestoreFile: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        // Current p1 inspection status
        OutlinedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("当前更新器校验器状态 (/dev/cnflasha1)", fontWeight = FontWeight.Bold)
                val rep = state.p1Report
                if (rep == null) {
                    Text(
                        "尚未读取 p1 分区。点击下方按钮将完整读回 25.1 MB p1、本地自动备份并分析当前公钥与 4 库校验状态。",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    Text(rep.trustState.label, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.primary)
                    Text("公钥 DER SHA-256: ${rep.keyDerSha256}", fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                    Text(
                        "机型 dat2=${rep.modelIdHex ?: "N/A"} · p1chksum=${if (rep.p1chksumValid) "正常" else "异常"} · initrd=${rep.initrdBytes} B",
                        fontSize = 12.sp
                    )
                }
                Button(
                    onClick = onInspectP1,
                    enabled = state.connected && !state.busy,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("读取并检测当前校验器")
                }
            }
        }

        // Public key selection card
        OutlinedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("1. 自定义签名公钥模式（推荐）", fontWeight = FontWeight.Bold)
                val key = state.selectedKey
                if (key != null) {
                    Text(key.displayName, fontWeight = FontWeight.Medium, fontSize = 13.sp)
                    Text(
                        "DER SHA-256: ${key.parsed.derSha256}",
                        fontFamily = FontFamily.Monospace,
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    Text(
                        "尚未选择公钥文件，请先选择 RSA-2048 .pem 公钥",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        fontSize = 12.sp
                    )
                }
                OutlinedButton(
                    onClick = onPickCustomPem,
                    enabled = !state.busy,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Icon(Icons.Default.FileOpen, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("选择公钥 (.pem)")
                }
                Button(
                    onClick = onApplyCustomKey,
                    enabled = state.connected && !state.busy && state.selectedKey != null,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("写入自定义公钥并启用校验解锁")
                }
            }
        }

        // Advanced bypass & restore card
        OutlinedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("2. 校验全放行与备份还原", fontWeight = FontWeight.Bold)
                OutlinedButton(
                    onClick = onApplyFullBypass,
                    enabled = state.connected && !state.busy,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("跳过签名与版本校验（免签刷机）")
                }
                OutlinedButton(
                    onClick = onPickRestoreFile,
                    enabled = state.connected && !state.busy,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Icon(Icons.Default.Restore, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("从备份还原 p1 (p1.bin / initrd.img)")
                }
            }
        }
    }
}

@Composable
private fun LogsAndBackupsTab(
    state: MainUiState,
    vm: MainViewModel,
    onExportBackup: (File) -> Unit,
) {
    val clipboard = LocalClipboardManager.current
    Column(modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("手机本地自动备份 (${state.localBackups.size})", fontWeight = FontWeight.Bold)
            TextButton(onClick = {
                clipboard.setText(AnnotatedString(state.logs.joinToString("\n")))
            }) {
                Text("复制全部日志")
            }
        }

        if (state.localBackups.isNotEmpty()) {
            LazyColumn(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 160.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                items(state.localBackups, key = { it.name }) { file ->
                    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                        Row(
                            modifier = Modifier.padding(8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(file.name, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                                Text(vm.formatBytes(file.length()), fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            TextButton(onClick = { onExportBackup(file) }, enabled = !state.busy) {
                                Text("导出")
                            }
                        }
                    }
                }
            }
        }

        HorizontalDivider()
        Text("运行日志", fontWeight = FontWeight.Bold)
        Surface(
            tonalElevation = 2.dp,
            shape = MaterialTheme.shapes.small,
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
        ) {
            LazyColumn(modifier = Modifier.padding(8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                items(state.logs) { line ->
                    Text(line, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                }
            }
        }
    }
}
