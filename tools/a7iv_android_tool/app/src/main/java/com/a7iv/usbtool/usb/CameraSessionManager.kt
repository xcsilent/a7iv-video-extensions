package com.a7iv.usbtool.usb

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import com.a7iv.usbtool.core.HashUtil
import com.a7iv.usbtool.worker.WorkerClient
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import java.io.Closeable

data class SonyUsbDeviceSummary(
    val device: UsbDevice,
    val vidPid: String,
    val isServiceMode: Boolean,
    val hasPermission: Boolean,
    val productName: String?,
)

class ActiveCameraSession(
    val transport: AndroidUsbTransport,
    val auth: SenserAuth,
    val wire: SenserWire,
    val jiritsu: JiritsuClient,
    val worker: WorkerClient,
    val serviceVidPid: String,
) : Closeable {
    override fun close() {
        try {
            worker.close()
        } catch (_: Throwable) {
        }
        try {
            if (wire.healthy) auth.stop()
        } catch (_: Throwable) {
        }
        try {
            transport.close()
        } catch (_: Throwable) {
        }
    }
}

/**
 * Manages Sony ILCE-7M4 USB discovery, Android permission prompts, MSC -> Service switch,
 * and single-session AArch64 worker bootstrap.
 */
class CameraSessionManager(private val context: Context) {

    companion object {
        const val ACTION_USB_PERMISSION = "com.a7iv.usbtool.USB_PERMISSION"
    }

    private val usbManager: UsbManager
        get() = context.getSystemService(Context.USB_SERVICE) as UsbManager

    fun listSonyDevices(): List<SonyUsbDeviceSummary> {
        return usbManager.deviceList.values
            .filter { dev ->
                dev.vendorId == AndroidUsbTransport.SONY_VID && (
                    dev.productId == AndroidUsbTransport.MSC_PID_M4 ||
                        dev.productId == AndroidUsbTransport.SERVICE_PID_M4 ||
                        dev.productId == AndroidUsbTransport.SERVICE_PID_LEGACY
                    )
            }
            .map { dev ->
                val isSvc = dev.productId == AndroidUsbTransport.SERVICE_PID_M4 ||
                    dev.productId == AndroidUsbTransport.SERVICE_PID_LEGACY
                SonyUsbDeviceSummary(
                    device = dev,
                    vidPid = AndroidUsbTransport.formatVidPid(dev),
                    isServiceMode = isSvc,
                    hasPermission = usbManager.hasPermission(dev),
                    productName = dev.productName,
                )
            }
            .sortedByDescending { it.isServiceMode }
    }

    suspend fun requestPermission(device: UsbDevice, timeoutMs: Long = 30_000L): Boolean {
        if (usbManager.hasPermission(device)) return true
        val deferred = CompletableDeferred<Boolean>()
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(ctx: Context, intent: Intent) {
                if (intent.action != ACTION_USB_PERMISSION) return
                @Suppress("DEPRECATION")
                val extraDev: UsbDevice? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
                } else {
                    intent.getParcelableExtra(UsbManager.EXTRA_DEVICE)
                }
                if (extraDev != null && extraDev.deviceId != device.deviceId) return
                val granted = intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)
                if (!deferred.isCompleted) deferred.complete(granted)
            }
        }
        val filter = IntentFilter(ACTION_USB_PERMISSION)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            context.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            context.registerReceiver(receiver, filter)
        }
        try {
            val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            } else {
                PendingIntent.FLAG_UPDATE_CURRENT
            }
            val pi = PendingIntent.getBroadcast(
                context,
                device.deviceId,
                Intent(ACTION_USB_PERMISSION).setPackage(context.packageName),
                flags
            )
            usbManager.requestPermission(device, pi)
            return withTimeout(timeoutMs) { deferred.await() }
        } finally {
            try {
                context.unregisterReceiver(receiver)
            } catch (_: Throwable) {
            }
        }
    }

    suspend fun openSession(onLog: (String) -> Unit): ActiveCameraSession = withContext(Dispatchers.IO) {
        val devices = listSonyDevices()
        if (devices.isEmpty()) {
            throw IllegalStateException("未检测到索尼相机 USB 设备。请使用 USB-C OTG 线连接相机，开机并选择“影像传输 (MSC)”")
        }
        if (devices.size > 1) {
            throw IllegalStateException("检测到多个索尼 USB 设备(${devices.joinToString { it.vidPid }})，请只连接一台 A7IV")
        }

        var serviceDevice: UsbDevice? = devices.firstOrNull { it.isServiceMode }?.device
        if (serviceDevice == null) {
            val msc = devices.first().device
            onLog("发现海量存储模式相机 ${AndroidUsbTransport.formatVidPid(msc)}，请求 USB 权限...")
            if (!requestPermission(msc)) {
                throw IllegalStateException("用户拒绝了相机 MSC 模式 USB 权限")
            }
            onLog("正在发送 Senser 切换认证 (MSC -> Service 054C:0336)...")
            val mscTransport = AndroidUsbTransport.open(usbManager, msc)
            try {
                val auth = SenserAuth(mscTransport)
                try {
                    auth.authenticateWithFallback(AuthDigestMode.FIRST4)
                } catch (e: Throwable) {
                    // Camera often drops off USB mid-exchange while re-enumerating to 0336
                    onLog("MSC 认证阶段结束(${e.message})，等待相机重枚举为服务模式...")
                }
            } finally {
                mscTransport.close()
            }

            // Wait up to 30 seconds for 054C:0336 (or 02A9) to appear
            val deadline = System.currentTimeMillis() + 30_000L
            while (System.currentTimeMillis() < deadline) {
                val svc = listSonyDevices().firstOrNull { it.isServiceMode }
                if (svc != null) {
                    serviceDevice = svc.device
                    break
                }
                Thread.sleep(400)
            }
            if (serviceDevice == null) {
                throw IllegalStateException("等待 30 秒未见服务模式设备 (054C:0336)。请检查 OTG 线或在相机屏幕重新确认 MSC 连接")
            }
        }

        val svcDev = serviceDevice!!
        val vidPid = AndroidUsbTransport.formatVidPid(svcDev)
        onLog("检测到服务模式设备 $vidPid，请求 USB 权限...")
        if (!requestPermission(svcDev)) {
            throw IllegalStateException("用户拒绝了服务模式设备 $vidPid 的 USB 权限")
        }

        val transport = AndroidUsbTransport.open(usbManager, svcDev)
        var authenticated = false
        var wire: SenserWire? = null
        try {
            val auth = SenserAuth(transport)
            onLog("正在执行服务模式 Senser 认证...")
            val usedMode = auth.authenticateWithFallback(AuthDigestMode.KEYAPPEND)
            authenticated = true
            onLog("服务模式认证成功 (mode=$usedMode)")

            val activeWire = SenserWire(transport)
            wire = activeWire
            val jiritsu = JiritsuClient(activeWire)
            val hasp = jiritsu.readProductInfoHasp()
            require(hasp.size >= 64) { "相机 ProductInfo HASP 响应异常 (${hasp.size} B)，拒绝加载 A7IV 工作器" }
            val haspAscii = hasp.toString(Charsets.ISO_8859_1)
            if (haspAscii.contains("ILCE-") && !haspAscii.contains("ILCE-7M4")) {
                throw IllegalStateException("检测到非 ILCE-7M4 机型，已拒绝注入工作器")
            }
            onLog("已校验 A7IV ProductInfo HASP (${hasp.size} B, sha256=${HashUtil.sha256Hex(hasp).take(12)}...)")

            val template = context.assets.open("libJit_template.so").use { it.readBytes() }
            val worker = WorkerClient.bootstrap(jiritsu, template, onLog)
            ActiveCameraSession(transport, auth, activeWire, jiritsu, worker, vidPid)
        } catch (e: Throwable) {
            if (authenticated && wire?.healthy != false) {
                try {
                    SenserAuth(transport).stop()
                } catch (_: Throwable) {
                }
            }
            transport.close()
            throw e
        }
    }
}
