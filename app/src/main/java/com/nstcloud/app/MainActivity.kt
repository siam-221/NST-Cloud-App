package com.nstcloud.app

import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.URLUtil
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.core.view.WindowCompat
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class MainActivity : ComponentActivity() {
    private lateinit var root: FrameLayout
    private lateinit var webView: WebView
    private lateinit var splash: LinearLayout
    private lateinit var splashMessage: TextView
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    private val startupExecutor = Executors.newSingleThreadExecutor()

    private val chooseFiles = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val callback = fileChooserCallback
        fileChooserCallback = null
        callback?.onReceiveValue(if (uris.isNullOrEmpty()) null else uris.toTypedArray())
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, true)
        window.statusBarColor = Color.rgb(242, 243, 238)
        window.navigationBarColor = Color.rgb(242, 243, 238)
        window.decorView.systemUiVisibility =
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)

        buildLayout()
        configureWebView()
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (::webView.isInitialized && webView.canGoBack()) {
                    webView.goBack()
                } else {
                    moveTaskToBack(true)
                }
            }
        })
        startLocalBackend()
    }

    private fun buildLayout() {
        root = FrameLayout(this).apply { setBackgroundColor(Color.rgb(242, 243, 238)) }
        webView = WebView(this).apply {
            visibility = View.GONE
            setBackgroundColor(Color.rgb(242, 243, 238))
        }
        root.addView(webView, FrameLayout.LayoutParams(-1, -1))

        splash = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(28), dp(28), dp(28), dp(28))
            setBackgroundColor(Color.rgb(242, 243, 238))
        }
        val mark = TextView(this).apply {
            text = "NST"
            textSize = 32f
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            setBackgroundColor(Color.rgb(8, 11, 18))
            letterSpacing = -0.04f
        }
        splash.addView(mark, LinearLayout.LayoutParams(dp(84), dp(84)).apply {
            bottomMargin = dp(18)
        })
        val title = TextView(this).apply {
            text = "NST Cloud"
            textSize = 27f
            setTextColor(Color.rgb(13, 16, 20))
            gravity = Gravity.CENTER
            setTypeface(typeface, android.graphics.Typeface.BOLD)
        }
        splash.addView(title)
        splashMessage = TextView(this).apply {
            text = "Starting your private cloud on this phone…"
            textSize = 14f
            setTextColor(Color.rgb(116, 120, 116))
            gravity = Gravity.CENTER
            setPadding(0, dp(8), 0, dp(18))
        }
        splash.addView(splashMessage)
        val spinner = ProgressBar(this).apply { isIndeterminate = true }
        splash.addView(spinner, LinearLayout.LayoutParams(dp(34), dp(34)))
        root.addView(splash, FrameLayout.LayoutParams(-1, -1))
        setContentView(root)
    }

    private fun configureWebView() {
        val settings: WebSettings = webView.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        settings.allowFileAccess = false
        settings.allowContentAccess = true
        settings.setSupportZoom(false)
        settings.builtInZoomControls = false
        settings.displayZoomControls = false
        settings.javaScriptCanOpenWindowsAutomatically = false
        settings.setSupportMultipleWindows(false)
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        CookieManager.getInstance().setAcceptCookie(true)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                val local = (uri.host == "127.0.0.1" || uri.host == "localhost") && uri.port == LOCAL_PORT
                if (local) return false
                return openExternal(uri)
            }

            @Suppress("DEPRECATION")
            override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean {
                val uri = Uri.parse(url)
                val local = (uri.host == "127.0.0.1" || uri.host == "localhost") && uri.port == LOCAL_PORT
                if (local) return false
                return openExternal(uri)
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                fileChooserCallback?.onReceiveValue(null)
                fileChooserCallback = filePathCallback
                val types = fileChooserParams?.acceptTypes
                    ?.flatMap { it.split(",") }
                    ?.map { it.trim() }
                    ?.filter { it.isNotBlank() }
                    ?.toTypedArray()
                    ?.takeIf { it.isNotEmpty() } ?: arrayOf("*/*")
                return try {
                    chooseFiles.launch(types)
                    true
                } catch (_: Exception) {
                    fileChooserCallback = null
                    false
                }
            }
        }

        webView.setDownloadListener(DownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            enqueueDownload(url, userAgent, contentDisposition, mimeType)
        })
    }

    private fun startLocalBackend() {
        splashMessage.text = "Preparing encrypted local storage…"
        startupExecutor.execute {
            try {
                val webRoot = File(filesDir, "nst-web")
                copyAssetFolder("web", webRoot)

                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(this))
                }
                Python.getInstance()
                    .getModule("mobile_server")
                    .callAttr("start_server", filesDir.absolutePath, webRoot.absolutePath, LOCAL_PORT)

                val ready = waitForServer()
                runOnUiThread {
                    if (ready) {
                        splash.visibility = View.GONE
                        webView.visibility = View.VISIBLE
                        webView.loadUrl("http://127.0.0.1:$LOCAL_PORT/")
                    } else {
                        splashMessage.text = "NST Cloud could not start. Close the app and try again."
                    }
                }
            } catch (error: Throwable) {
                runOnUiThread {
                    splashMessage.text = "App startup failed: ${error.message ?: error.javaClass.simpleName}"
                }
            }
        }
    }

    private fun waitForServer(): Boolean {
        repeat(60) {
            try {
                val connection = URL("http://127.0.0.1:$LOCAL_PORT/_nst_health").openConnection() as HttpURLConnection
                connection.connectTimeout = 600
                connection.readTimeout = 600
                val ok = connection.responseCode == 200
                connection.disconnect()
                if (ok) return true
            } catch (_: Exception) {
                Thread.sleep(350)
            }
        }
        return false
    }

    private fun copyAssetFolder(assetPath: String, destination: File) {
        val children = assets.list(assetPath) ?: emptyArray()
        if (children.isNotEmpty()) {
            if (!destination.exists()) destination.mkdirs()
            for (child in children) {
                copyAssetFolder("$assetPath/$child", File(destination, child))
            }
        } else {
            destination.parentFile?.mkdirs()
            assets.open(assetPath).use { input -> destination.outputStream().use { output -> input.copyTo(output) } }
        }
    }

    private fun enqueueDownload(url: String, userAgent: String?, contentDisposition: String?, mimeType: String?) {
        try {
            val request = DownloadManager.Request(Uri.parse(url))
            request.setTitle(URLUtil.guessFileName(url, contentDisposition, mimeType))
            request.setDescription("Downloading from NST Cloud")
            request.setMimeType(mimeType ?: "application/octet-stream")
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            request.setDestinationInExternalPublicDir(
                Environment.DIRECTORY_DOWNLOADS,
                URLUtil.guessFileName(url, contentDisposition, mimeType)
            )
            if (!userAgent.isNullOrBlank()) request.addRequestHeader("User-Agent", userAgent)
            CookieManager.getInstance().getCookie(url)?.let { request.addRequestHeader("Cookie", it) }
            request.setAllowedOverMetered(true)
            request.setAllowedOverRoaming(false)
            val manager = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            manager.enqueue(request)
        } catch (error: Exception) {
            runOnUiThread { splashMessage.text = "Download failed: ${error.message}"; splash.visibility = View.VISIBLE }
        }
    }

    private fun openExternal(uri: Uri): Boolean {
        return try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
            true
        } catch (_: Exception) {
            true
        }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    override fun onDestroy() {
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = null
        if (::webView.isInitialized) {
            webView.stopLoading()
            webView.destroy()
        }
        startupExecutor.shutdownNow()
        super.onDestroy()
    }

    companion object {
        private const val LOCAL_PORT = 8765
    }
}
