package com.a7iv.usbtool.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.a7iv.usbtool.core.NormalizedRsaPublicKey
import com.a7iv.usbtool.core.P1InspectionReport
import com.a7iv.usbtool.core.P1PatchPlan
import com.a7iv.usbtool.core.P1Patcher
import com.a7iv.usbtool.core.PublicKeyUtil
import com.a7iv.usbtool.core.SquashFsNative
import com.a7iv.usbtool.core.VersionBcd
import com.a7iv.usbtool.service.UsbTaskService
import com.a7iv.usbtool.usb.ActiveCameraSession
import com.a7iv.usbtool.usb.CameraSessionManager
import com.a7iv.usbtool.usb.SonyUsbDeviceSummary
import com.a7iv.usbtool.worker.CameraWorkerStatus
import com.a7iv.usbtool.worker.PartitionInfo
import com.a7iv.usbtool.worker.WorkerClient
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean

enum class BackupDestination { SD_CARD, PHONE_USB }

data class SelectedPemKey(
    val displayName: String,
    val rawBytes: ByteArray,
    val parsed: NormalizedRsaPublicKey,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is SelectedPemKey) return false
        return displayName == other.displayName &&
            rawBytes.contentEquals(other.rawBytes) &&
            parsed == other.parsed
    }

    override fun hashCode(): Int {
        var result = displayName.hashCode()
        result = 31 * result + rawBytes.contentHashCode()
        result = 31 * result + parsed.hashCode()
        return result
    }
}

data class PendingP1Confirm(
    val plan: P1PatchPlan,
    val backupFile: File,
)

data class MainUiState(
    val detectedDevices: List<SonyUsbDeviceSummary> = emptyList(),
    val connected: Boolean = false,
    val serviceVidPid: String? = null,
    val workerStatus: CameraWorkerStatus? = null,
    val partitions: List<PartitionInfo> = emptyList(),
    val backupDestination: BackupDestination = BackupDestination.SD_CARD,
    val busy: Boolean = false,
    val busyTitle: String = "",
    val busyDetail: String = "",
    val progress: Float? = null,
    val p1Report: P1InspectionReport? = null,
    val p1BackupFile: File? = null,
    val selectedKey: SelectedPemKey? = null,
    val pendingP1Confirm: PendingP1Confirm? = null,
    val lastMessage: String? = null,
    val lastError: String? = null,
    val logs: List<String> = emptyList(),
    val localBackups: List<File> = emptyList(),
)

class MainViewModel(application: Application) : AndroidViewModel(application) {

    private val appContext = application.applicationContext
    private val sessionManager = CameraSessionManager(appContext)
    private val backupRoot = File(appContext.filesDir, "backups").apply { mkdirs() }
    private val workRoot = File(appContext.cacheDir, "sqfs_work").apply { mkdirs() }
    private val p1Patcher = P1Patcher(SquashFsNative, workRoot)

    @Volatile
    private var activeSession: ActiveCameraSession? = null
    private var cachedP1Bytes: ByteArray? = null
    private val taskRunning = AtomicBoolean(false)
    private val cleared = AtomicBoolean(false)

    companion object {
        private const val MAX_PEM_FILE_BYTES = 64 * 1024
        private const val MAX_RESTORE_FILE_BYTES = 32 * 1024 * 1024
    }

    private val _state = MutableStateFlow(MainUiState())
    val state: StateFlow<MainUiState> = _state.asStateFlow()

    init {
        refreshUsbDevices()
        refreshLocalBackups()
    }

    private fun timestamp(): String =
        SimpleDateFormat("HH:mm:ss", Locale.US).format(Date())

    private fun fileStamp(): String =
        SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())

    fun appendLog(msg: String) {
        val line = "[${timestamp()}] $msg"
        _state.update { s ->
            val next = (s.logs + line).takeLast(300)
            s.copy(logs = next)
        }
    }

    fun clearBanner() {
        _state.update { it.copy(lastMessage = null, lastError = null) }
    }

    fun refreshUsbDevices() {
        val list = sessionManager.listSonyDevices()
        _state.update { it.copy(detectedDevices = list) }
    }

    fun onUsbDetached() {
        val list = sessionManager.listSonyDevices()
        _state.update { it.copy(detectedDevices = list) }
        if (!taskRunning.get() && activeSession != null && list.none { it.isServiceMode }) {
            val stale = activeSession
            activeSession = null
            cachedP1Bytes = null
            if (stale != null) {
                Thread({
                    try {
                        stale.close()
                    } catch (_: Throwable) {
                    }
                }, "a7iv-usb-detach-close").apply { isDaemon = true }.start()
            }
            _state.update {
                it.copy(
                    connected = false,
                    serviceVidPid = null,
                    workerStatus = null,
                    partitions = emptyList(),
                    p1Report = null,
                    pendingP1Confirm = null,
                    lastError = "检测到相机 USB 已断开，连接已重置",
                )
            }
            appendLog("检测到相机 USB 已断开，已清理旧会话")
        }
    }

    private fun readUriBytesBounded(uri: Uri, maxBytes: Int, label: String): ByteArray {
        return appContext.contentResolver.openInputStream(uri)?.use { inp ->
            val out = ByteArrayOutputStream()
            val buf = ByteArray(16 * 1024)
            var total = 0
            while (true) {
                val n = inp.read(buf)
                if (n < 0) break
                total += n
                require(total <= maxBytes) { "$label 文件过大（超过 ${formatBytes(maxBytes.toLong())} 安全上限）" }
                out.write(buf, 0, n)
            }
            out.toByteArray()
        } ?: throw IllegalStateException("无法读取所选 $label 文件")
    }

    private fun writeFileAtomically(target: File, data: ByteArray) {
        val tmp = File(target.parentFile, "${target.name}.tmp")
        try {
            tmp.writeBytes(data)
            if (target.exists()) target.delete()
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
        } catch (e: Throwable) {
            tmp.delete()
            throw e
        }
    }

    fun refreshLocalBackups() {
        val files = backupRoot.listFiles()?.filter { it.isFile }?.sortedByDescending { it.lastModified() } ?: emptyList()
        _state.update { it.copy(localBackups = files) }
    }

    fun setBackupDestination(dest: BackupDestination) {
        _state.update { it.copy(backupDestination = dest) }
    }

    fun selectCustomPemUri(uri: Uri, displayName: String) {
        viewModelScope.launch {
            try {
                val raw = withContext(Dispatchers.IO) {
                    readUriBytesBounded(uri, MAX_PEM_FILE_BYTES, "PEM 公钥")
                }
                val parsed = PublicKeyUtil.parseRsa2048Pem(raw)
                _state.update {
                    it.copy(
                        selectedKey = SelectedPemKey(displayName, raw, parsed),
                        lastMessage = "已加载自定义 RSA-2048 公钥: $displayName (${parsed.derSha256.take(12)}...)",
                        lastError = null,
                    )
                }
                appendLog("已选择自定义公钥: $displayName, DER SHA-256=${parsed.derSha256}")
            } catch (e: Throwable) {
                val err = "无效的公钥文件: ${e.message}"
                _state.update { it.copy(lastError = err, lastMessage = null) }
                appendLog(err)
            }
        }
    }

    private inline fun runTask(
        title: String,
        useForeground: Boolean = true,
        crossinline block: suspend () -> Unit,
    ) {
        if (!taskRunning.compareAndSet(false, true)) return
        viewModelScope.launch {
            _state.update {
                it.copy(
                    busy = true,
                    busyTitle = title,
                    busyDetail = "准备中...",
                    progress = null,
                    lastError = null,
                    lastMessage = null,
                )
            }
            if (useForeground) UsbTaskService.start(appContext, title, "请勿拔下 USB 或关闭相机")
            try {
                block()
            } catch (e: Throwable) {
                val msg = e.message ?: e.javaClass.simpleName
                appendLog("错误: $msg")
                _state.update { it.copy(lastError = msg) }
            } finally {
                if (useForeground) UsbTaskService.stop(appContext)
                _state.update { it.copy(busy = false, busyTitle = "", busyDetail = "", progress = null) }
                taskRunning.set(false)
                if (cleared.get()) {
                    closeSessionAsync()
                } else {
                    refreshUsbDevices()
                    refreshLocalBackups()
                }
            }
        }
    }

    private fun updateBusy(detail: String, progress: Float? = null) {
        _state.update { it.copy(busyDetail = detail, progress = progress) }
        UsbTaskService.update(appContext, _state.value.busyTitle.ifEmpty { "A7IV USB 任务" }, detail)
    }

    fun connectCamera() {
        runTask("连接 A7IV 相机") {
            disconnectInternal()
            val session = sessionManager.openSession { msg ->
                appendLog(msg)
                updateBusy(msg)
            }
            activeSession = session
            updateBusy("正在读取相机分区表...")
            val parts = withContext(Dispatchers.IO) { session.worker.listPartitions() }
            appendLog("已识别 ${parts.size} 个 eMMC 分区")
            _state.update {
                it.copy(
                    connected = true,
                    serviceVidPid = session.serviceVidPid,
                    workerStatus = session.worker.initialStatus,
                    partitions = parts,
                    lastMessage = "已连接服务模式 (${session.serviceVidPid})，机身版本 ${session.worker.initialStatus.dat4Version ?: "未知"}",
                )
            }
        }
    }

    fun disconnectCamera() {
        runTask("断开相机连接", useForeground = false) {
            disconnectInternal()
            _state.update { it.copy(lastMessage = "已安全关闭相机工作器并释放 USB 连接") }
        }
    }

    private suspend fun disconnectInternal() {
        withContext(Dispatchers.IO) {
            activeSession?.let {
                appendLog("正在安全退出相机侧工作器...")
                it.close()
            }
            activeSession = null
            cachedP1Bytes = null
        }
        _state.update {
            it.copy(
                connected = false,
                serviceVidPid = null,
                workerStatus = null,
                partitions = emptyList(),
                p1Report = null,
                pendingP1Confirm = null,
            )
        }
    }

    fun backupPartitionToSd(partitionName: String) {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("备份 $partitionName 到相机 SD 卡") {
            appendLog("开始直写备份 /dev/$partitionName -> 相机 SD 卡...")
            val result = withContext(Dispatchers.IO) {
                session.worker.dumpPartitionToSd(partitionName) { done, total, stage ->
                    val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                    val stageTxt = when (stage) {
                        1 -> "SD 卡已就绪"
                        2 -> "Flash -> SD 拷贝中"
                        3 -> "正在 fsync 落盘"
                        4 -> "完成"
                        else -> "处理中"
                    }
                    updateBusy(
                        "$stageTxt: ${formatBytes(done)} / ${formatBytes(total)}",
                        frac
                    )
                }
            }
            val msg = "备份完成: ${result.sdPath} (${formatBytes(result.totalBytes)})\nSHA-256: ${result.sha256}"
            appendLog(msg)
            _state.update { it.copy(lastMessage = msg) }
        }
    }

    fun backupKeyPartitionsToSd() {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        val resolved = WorkerClient.resolveKeyBackupTargets(_state.value.partitions)
        if (resolved.missingLabels.isNotEmpty()) {
            val foundDesc = if (resolved.targets.isEmpty()) "无" else resolved.targets.joinToString(", ")
            val err = "缺少关键分区：${resolved.missingLabels.joinToString("、")}（当前仅检测到：$foundDesc）。已中止一键备份，请检查分区列表或单独备份。"
            appendLog("一键备份中止: $err")
            _state.update { it.copy(lastError = err) }
            return
        }
        val targets = resolved.targets
        runTask("一键备份关键分区到 SD 卡") {
            val summaries = mutableListOf<String>()
            for ((idx, name) in targets.withIndex()) {
                appendLog("[${idx + 1}/${targets.size}] 备份 $name -> SD 卡...")
                val res = withContext(Dispatchers.IO) {
                    session.worker.dumpPartitionToSd(name) { done, total, _ ->
                        val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                        updateBusy("[${idx + 1}/${targets.size}] $name: ${formatBytes(done)} / ${formatBytes(total)}", frac)
                    }
                }
                summaries += "$name (${res.sha256.take(12)}...)"
                appendLog("完成 $name -> ${res.sdPath}, SHA-256=${res.sha256}")
            }
            _state.update {
                it.copy(lastMessage = "一键备份至 SD:/A7IV_BACKUP/ 完成: ${summaries.joinToString(", ")}")
            }
        }
    }

    fun backupPartitionToPhoneUri(partitionName: String, targetUri: Uri) {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("USB 读回 $partitionName 到手机") {
            appendLog("开始通过 USB 流式读回 /dev/$partitionName ...")
            val result = withContext(Dispatchers.IO) {
                appContext.contentResolver.openOutputStream(targetUri)?.use { out ->
                    session.worker.readPartitionToStream(partitionName, out) { done, total ->
                        val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                        updateBusy("USB 读回 $partitionName: ${formatBytes(done)} / ${formatBytes(total)}", frac)
                    }
                } ?: throw IllegalStateException("无法打开目标输出文件")
            }
            val msg = "USB 读回并校验完成: $partitionName (${formatBytes(result.totalBytes)})\nSHA-256: ${result.sha256}"
            appendLog(msg)
            _state.update { it.copy(lastMessage = msg) }
        }
    }

    fun modifyDat4Version(targetVersion: String) {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("修改相机版本号 -> $targetVersion") {
            VersionBcd.encode(targetVersion) // validate before touching device
            val fresh = withContext(Dispatchers.IO) { session.worker.ping() }
            val currentVer = fresh.dat4Version
                ?: throw IllegalStateException("未能读取相机当前 /setting/updater/dat4 版本号")

            // Persist local backup of dat4.orig atomically
            val origBytes = VersionBcd.encode(currentVer)
            val bFile = File(backupRoot, "dat4_${currentVer}_${fileStamp()}.orig")
            withContext(Dispatchers.IO) { writeFileAtomically(bFile, origBytes) }
            appendLog("已保存原 dat4 备份: ${bFile.name} (${VersionBcd.toHex(origBytes)})")

            updateBusy("正在原子写入 /setting/updater/dat4 ($currentVer -> $targetVersion)...")
            val res = withContext(Dispatchers.IO) {
                session.worker.writeDat4Version(currentVer, targetVersion)
            }
            val updatedStatus = withContext(Dispatchers.IO) { session.worker.ping() }
            _state.update {
                it.copy(
                    workerStatus = updatedStatus,
                    lastMessage = if (res.noChange) {
                        "当前版本已是 ${res.newVersion}，无需写入"
                    } else {
                        "版本号已安全修改并回读校验通过: ${res.oldVersion} -> ${res.newVersion}。\n请拔线并重启相机使机身显示版本刷新。"
                    }
                )
            }
            appendLog("dat4 修改完成: ${res.oldVersion} -> ${res.newVersion} (noChange=${res.noChange})")
        }
    }

    fun inspectCameraP1() {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("读取并分析 p1 校验器") {
            val (p1Bytes, backupFile, report) = pullAndInspectP1(session)
            cachedP1Bytes = p1Bytes
            _state.update {
                it.copy(
                    p1Report = report,
                    p1BackupFile = backupFile,
                    lastMessage = "p1 检测完成：${report.trustState.label}\n当前公钥指纹: ${report.keyDerSha256.take(16)}...\n已自动备份至 ${backupFile.name}",
                )
            }
        }
    }

    private suspend fun pullAndInspectP1(session: ActiveCameraSession): Triple<ByteArray, File, P1InspectionReport> {
        appendLog("开始读取完整 /dev/cnflasha1 (25,100,288 B)...")
        val (p1Bytes, rb) = withContext(Dispatchers.IO) {
            session.worker.readPartitionBytes("cnflasha1") { done, total ->
                val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                updateBusy("读取 p1: ${formatBytes(done)} / ${formatBytes(total)}", frac)
            }
        }
        appendLog("p1 读取并核对全盘哈希通过: SHA-256=${rb.sha256}")

        val backupFile = File(backupRoot, "p1_cnflasha1_${fileStamp()}_${rb.sha256.take(8)}.bin")
        withContext(Dispatchers.IO) { writeFileAtomically(backupFile, p1Bytes) }
        appendLog("已持久化本地完整 p1 备份: ${backupFile.name}")

        updateBusy("正在解析 FAT + SquashFS initrd + ELF 校验器...")
        val report = withContext(Dispatchers.IO) { p1Patcher.inspect(p1Bytes) }
        appendLog("p1 状态=${report.trustState.label}, key=${report.keyDerSha256.take(16)}..., p1chksum=${report.p1chksumValid}")
        return Triple(p1Bytes, backupFile, report)
    }

    fun prepareCustomKeyPlan() {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        val key = _state.value.selectedKey ?: run {
            _state.update { it.copy(lastError = "请先指定 RSA-2048 签名公钥文件 (.pem)") }
            return
        }
        runTask("构建自定义公钥 p1 补丁") {
            val p1Bytes: ByteArray
            val backupFile: File
            if (cachedP1Bytes != null && _state.value.p1BackupFile != null) {
                p1Bytes = cachedP1Bytes!!
                backupFile = _state.value.p1BackupFile!!
            } else {
                val pulled = pullAndInspectP1(session)
                p1Bytes = pulled.first
                backupFile = pulled.second
                cachedP1Bytes = p1Bytes
                _state.update { it.copy(p1Report = pulled.third, p1BackupFile = backupFile) }
            }

            updateBusy("正在重封 SquashFS initrd 并执行全量回读校验...")
            val plan = withContext(Dispatchers.IO) {
                p1Patcher.prepareCustomPublicKey(p1Bytes, key.rawBytes)
            }
            if (plan.noChange) {
                _state.update { it.copy(lastMessage = "相机 p1 已信任该公钥 (${key.parsed.derSha256.take(12)}...)，无需写入") }
                appendLog("p1 已处于目标公钥信任状态，跳过写入")
            } else {
                appendLog("已生成补丁方案: ${plan.modeLabel}, 差异窗口=${plan.windows.size}, 变更字节=${plan.changedBytes}")
                _state.update { it.copy(pendingP1Confirm = PendingP1Confirm(plan, backupFile)) }
            }
        }
    }

    fun prepareBypassPlan() {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("构建免签+跨版本全放行补丁") {
            val p1Bytes: ByteArray
            val backupFile: File
            if (cachedP1Bytes != null && _state.value.p1BackupFile != null) {
                p1Bytes = cachedP1Bytes!!
                backupFile = _state.value.p1BackupFile!!
            } else {
                val pulled = pullAndInspectP1(session)
                p1Bytes = pulled.first
                backupFile = pulled.second
                cachedP1Bytes = p1Bytes
                _state.update { it.copy(p1Report = pulled.third, p1BackupFile = backupFile) }
            }

            updateBusy("正在重封 SquashFS initrd 并执行全量回读校验...")
            val plan = withContext(Dispatchers.IO) { p1Patcher.prepareFullBypass(p1Bytes) }
            if (plan.noChange) {
                _state.update { it.copy(lastMessage = "相机 p1 已处于全放行状态，无需写入") }
            } else {
                appendLog("已生成全放行方案: 差异窗口=${plan.windows.size}, 变更字节=${plan.changedBytes}")
                _state.update { it.copy(pendingP1Confirm = PendingP1Confirm(plan, backupFile)) }
            }
        }
    }

    fun prepareRestorePlanFromUri(uri: Uri, displayName: String) {
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "请先连接相机") }
            return
        }
        runTask("准备从备份还原 p1") {
            val backupBytes = withContext(Dispatchers.IO) {
                readUriBytesBounded(uri, MAX_RESTORE_FILE_BYTES, "备份文件 $displayName")
            }
            val p1Bytes: ByteArray
            val backupFile: File
            if (cachedP1Bytes != null && _state.value.p1BackupFile != null) {
                p1Bytes = cachedP1Bytes!!
                backupFile = _state.value.p1BackupFile!!
            } else {
                val pulled = pullAndInspectP1(session)
                p1Bytes = pulled.first
                backupFile = pulled.second
                cachedP1Bytes = p1Bytes
                _state.update { it.copy(p1Report = pulled.third, p1BackupFile = backupFile) }
            }

            updateBusy("正在校验备份文件并计算差异窗口...")
            val plan = withContext(Dispatchers.IO) { p1Patcher.prepareRestore(p1Bytes, backupBytes) }
            if (plan.noChange) {
                _state.update { it.copy(lastMessage = "当前相机 p1 与备份文件一致，无需还原") }
            } else {
                appendLog("还原方案已就绪 ($displayName): 差异窗口=${plan.windows.size}, 变更字节=${plan.changedBytes}")
                _state.update { it.copy(pendingP1Confirm = PendingP1Confirm(plan, backupFile)) }
            }
        }
    }

    fun dismissP1Confirm() {
        _state.update { it.copy(pendingP1Confirm = null) }
    }

    fun executePendingP1Plan() {
        val pending = _state.value.pendingP1Confirm ?: return
        val session = activeSession ?: run {
            _state.update { it.copy(lastError = "相机连接已断开，取消写入", pendingP1Confirm = null) }
            return
        }
        _state.update { it.copy(pendingP1Confirm = null) }

        runTask("写入 p1 校验器 (${pending.plan.modeLabel})") {
            val plan = pending.plan
            appendLog("开始提交 p1 事务: ${plan.modeLabel} (${plan.windows.size} 个窗口, ${plan.changedBytes} 变更字节)...")
            val res = withContext(Dispatchers.IO) {
                session.worker.commitP1Windows(plan.originalP1, plan.candidateP1, plan.windows) { step, done, total ->
                    val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                    updateBusy("$step ($done/$total)", frac)
                }
            }
            appendLog("p1 写入成功! writeCalls=${res.writeCalls}, writeBytes=${res.writeBytes}, afterSHA=${res.afterSha256}")

            // Independent full readback verification
            updateBusy("正在执行独立完整回读校验...")
            val (rbBytes, rb) = withContext(Dispatchers.IO) {
                session.worker.readPartitionBytes("cnflasha1") { done, total ->
                    val frac = if (total > 0) done.toFloat() / total.toFloat() else null
                    updateBusy("独立回读校验: ${formatBytes(done)} / ${formatBytes(total)}", frac)
                }
            }
            require(rb.sha256 == res.afterSha256) {
                "独立回读哈希(${rb.sha256})与提交哈希(${res.afterSha256})不一致"
            }
            val verifiedReport = withContext(Dispatchers.IO) { p1Patcher.inspect(rbBytes) }
            cachedP1Bytes = rbBytes
            _state.update {
                it.copy(
                    p1Report = verifiedReport,
                    lastMessage = "p1 校验器修改并独立完整回读校验通过！\n当前状态：${verifiedReport.trustState.label}\n公钥指纹：${verifiedReport.keyDerSha256.take(16)}...",
                )
            }
            appendLog("独立完整回读验证通过: ${verifiedReport.trustState.label}")
        }
    }

    fun exportLocalBackupToUri(backupFile: File, targetUri: Uri) {
        runTask("导出备份 ${backupFile.name}", useForeground = false) {
            withContext(Dispatchers.IO) {
                appContext.contentResolver.openOutputStream(targetUri)?.use { out ->
                    backupFile.inputStream().use { inp -> inp.copyTo(out) }
                } ?: throw IllegalStateException("无法打开导出路径")
            }
            _state.update { it.copy(lastMessage = "已导出备份文件: ${backupFile.name}") }
            appendLog("已导出本地备份: ${backupFile.name}")
        }
    }

    private fun closeSessionAsync() {
        val session = activeSession
        activeSession = null
        cachedP1Bytes = null
        if (session != null) {
            Thread({
                try {
                    session.close()
                } catch (_: Throwable) {
                }
            }, "a7iv-session-close").apply { isDaemon = true }.start()
        }
    }

    override fun onCleared() {
        cleared.set(true)
        // Avoid pulling the USB connection out from under an in-flight write transaction;
        // runTask's finally block will close the session once the transaction settles.
        if (!taskRunning.get()) {
            closeSessionAsync()
        }
        super.onCleared()
    }

    fun formatBytes(bytes: Long): String = when {
        bytes >= 1024L * 1024L * 1024L -> String.format(Locale.US, "%.2f GiB", bytes / (1024.0 * 1024.0 * 1024.0))
        bytes >= 1024L * 1024L -> String.format(Locale.US, "%.2f MiB", bytes / (1024.0 * 1024.0))
        bytes >= 1024L -> String.format(Locale.US, "%.1f KiB", bytes / 1024.0)
        else -> "$bytes B"
    }
}
