package com.example.romludopata

import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.ViewGroup
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.animation.*
import androidx.compose.animation.core.*
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import com.example.romludopata.theme.InterFont
import com.example.romludopata.theme.ROMLUDOPATATheme
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private const val DEFAULT_RENDER_URL  = "https://rom-ludopata.onrender.com"
private const val AUTO_RETRY_MS       = 10_000L

// ── Paleta de colores ────────────────────────────────────────────────────────
private val BgDeep        = Color(0xFF08090E)
private val BgSurface     = Color(0xFF0F111A)
private val BgElevated    = Color(0xFF161926)
private val AccentGreen   = Color(0xFF00C896)
private val AccentGreenDim= Color(0x2000C896)
private val TextPrimary   = Color(0xFFF1F5F9)
private val TextSecondary = Color(0xFF64748B)
private val DividerColor  = Color(0xFF1E2535)
// ─────────────────────────────────────────────────────────────────────────────

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            ROMLUDOPATATheme {
                val context = LocalContext.current
                val deviceId = remember {
                    Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID) ?: "unknown-android"
                }
                val deviceModel = remember {
                    "${Build.MANUFACTURER} ${Build.MODEL}".trim()
                }
                val deviceHeaders = remember(deviceId, deviceModel) {
                    mapOf(
                        "X-Device-Id" to deviceId,
                        "X-Device-Model" to deviceModel
                    )
                }

                val currentUrl = DEFAULT_RENDER_URL

                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color    = BgDeep
                ) {
                    var webViewRef         by remember { mutableStateOf<WebView?>(null) }
                    var isLoading          by remember { mutableStateOf(true) }
                    var isError            by remember { mutableStateOf(false) }
                    var loadProgress       by remember { mutableIntStateOf(0) }
                    var showDoneToast      by remember { mutableStateOf(false) }

                    val scope = rememberCoroutineScope()

                    // Auto-retry si hay error
                    LaunchedEffect(isError) {
                        if (isError) {
                            delay(AUTO_RETRY_MS)
                            if (isError) {
                                isError = false
                                isLoading = true
                                webViewRef?.reload()
                            }
                        }
                    }

                    BackHandler(enabled = webViewRef?.canGoBack() == true) {
                        webViewRef?.goBack()
                    }

                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .safeDrawingPadding()
                    ) {
                        // ── WebView ───────────────────────────────────────────
                        AndroidView(
                            modifier = Modifier.fillMaxSize(),
                            factory  = { ctx ->
                                WebView(ctx).apply {
                                    layoutParams = ViewGroup.LayoutParams(
                                        ViewGroup.LayoutParams.MATCH_PARENT,
                                        ViewGroup.LayoutParams.MATCH_PARENT
                                    )
                                    webViewClient = object : WebViewClient() {
                                        override fun onPageStarted(v: WebView?, url: String?, fav: Bitmap?) {
                                            super.onPageStarted(v, url, fav)
                                            isLoading = true
                                            isError = false
                                        }
                                        override fun onPageFinished(v: WebView?, url: String?) {
                                            super.onPageFinished(v, url)
                                            isLoading = false
                                            showDoneToast = true
                                            scope.launch { delay(2_000L); showDoneToast = false }
                                        }
                                        override fun onReceivedError(v: WebView?, req: WebResourceRequest?, err: WebResourceError?) {
                                            super.onReceivedError(v, req, err)
                                            if (req?.isForMainFrame == true) {
                                                isError = true
                                                isLoading = false
                                            }
                                        }
                                    }
                                    webChromeClient = object : android.webkit.WebChromeClient() {
                                        override fun onProgressChanged(v: WebView?, p: Int) {
                                            super.onProgressChanged(v, p)
                                            loadProgress = p
                                        }
                                    }
                                    settings.javaScriptEnabled   = true
                                    settings.domStorageEnabled    = true
                                    @Suppress("DEPRECATION")
                                    settings.databaseEnabled      = true
                                    settings.allowFileAccess      = true
                                    settings.allowContentAccess   = true
                                    settings.loadWithOverviewMode = true
                                    settings.useWideViewPort      = true
                                    settings.mixedContentMode     =
                                        android.webkit.WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                                    webViewRef = this
                                    loadUrl(currentUrl, deviceHeaders)
                                }
                            },
                            update = {}
                        )

                        // ── Barra de progreso discreta arriba (sin pantalla bloqueante) ──
                        if (isLoading && !isError) {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(3.dp)
                                    .align(Alignment.TopCenter)
                                    .background(DividerColor)
                            ) {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth((loadProgress.coerceAtLeast(12)) / 100f)
                                        .fillMaxHeight()
                                        .background(AccentGreen)
                                )
                            }
                        }

                        // ── Botón flotante discreto de recarga mientras carga ──
                        if (isLoading && !isError) {
                            Surface(
                                shape = RoundedCornerShape(16.dp),
                                color = BgElevated.copy(alpha = 0.9f),
                                modifier = Modifier
                                    .align(Alignment.TopEnd)
                                    .padding(10.dp)
                                    .clickable { webViewRef?.loadUrl(currentUrl, deviceHeaders) }
                            ) {
                                Text(
                                    text = if (loadProgress > 0) "↻ $loadProgress%" else "↻ Conectando...",
                                    fontSize = 11.sp,
                                    color = AccentGreen,
                                    fontWeight = FontWeight.SemiBold,
                                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp)
                                )
                            }
                        }

                        // ── Pantalla de error ─────────────────────────────────
                        AnimatedVisibility(
                            visible = isError,
                            enter   = fadeIn(tween(300)),
                            exit    = fadeOut(tween(300))
                        ) {
                            ErrorScreen(
                                retryTotalMs = AUTO_RETRY_MS,
                                onRetryNow   = {
                                    isError = false
                                    isLoading = true
                                    webViewRef?.reload()
                                }
                            )
                        }

                        // ── Toast "Conectado" ─────────────────────────────────
                        AnimatedVisibility(
                            visible  = showDoneToast,
                            enter    = slideInVertically(initialOffsetY = { it }) + fadeIn(),
                            exit     = slideOutVertically(targetOffsetY  = { it }) + fadeOut(),
                            modifier = Modifier.align(Alignment.BottomCenter)
                        ) {
                            ConnectedToast()
                        }
                    }
                }
            }
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// PANTALLA DE CARGA
// ─────────────────────────────────────────────────────────────────────────────
@Composable
private fun LoadingScreen(
    currentUrl: String,
    progress: Int,
    countdown: Int,
    isColdStart: Boolean,
    onOpenSettings: () -> Unit
) {
    Box(
        modifier          = Modifier
            .fillMaxSize()
            .background(BgDeep),
        contentAlignment  = Alignment.Center
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier            = Modifier
                .fillMaxWidth()
                .padding(horizontal = 40.dp)
        ) {
            LogoMark()

            Spacer(Modifier.height(24.dp))

            Text(
                text       = "ROM SPORT",
                fontFamily = InterFont,
                fontWeight = FontWeight.Bold,
                fontSize   = 24.sp,
                color      = TextPrimary,
                letterSpacing = 2.sp
            )
            Text(
                text       = "Terminal Cuantitativa v2.0",
                fontFamily = InterFont,
                fontWeight = FontWeight.Normal,
                fontSize   = 12.sp,
                color      = AccentGreen,
                letterSpacing = 1.sp
            )

            Spacer(Modifier.height(36.dp))

            // Barra de progreso
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(2.dp)
                    .clip(RoundedCornerShape(1.dp))
                    .background(DividerColor)
            ) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth(progress / 100f)
                        .fillMaxHeight()
                        .background(
                            Brush.horizontalGradient(
                                listOf(AccentGreen, Color(0xFF00E5B0))
                            )
                        )
                )
            }

            Spacer(Modifier.height(14.dp))

            Text(
                text      = if (progress > 0) "Cargando $progress%..." else "Conectando al servidor...",
                fontFamily = InterFont,
                fontWeight = FontWeight.Normal,
                fontSize  = 12.sp,
                color     = TextSecondary
            )

            Spacer(Modifier.height(8.dp))

            Text(
                text      = currentUrl,
                fontFamily = InterFont,
                fontWeight = FontWeight.Light,
                fontSize  = 10.sp,
                color     = TextSecondary.copy(alpha = 0.7f),
                textAlign = TextAlign.Center
            )

            // Bloque cold-start (solo para Render)
            if (isColdStart) {
                Spacer(Modifier.height(32.dp))
                HorizontalDivider(color = DividerColor, thickness = 1.dp)
                Spacer(Modifier.height(20.dp))

                Text(
                    text       = if (countdown > 0) "${countdown}s" else "...",
                    fontFamily = InterFont,
                    fontWeight = FontWeight.Bold,
                    fontSize   = 44.sp,
                    color      = AccentGreen
                )

                Spacer(Modifier.height(8.dp))

                Text(
                    text      = "Despertando servidor en la nube...\nPuedes cambiar a Servidor Local en opciones.",
                    fontFamily = InterFont,
                    fontWeight = FontWeight.Normal,
                    fontSize  = 11.sp,
                    color     = TextSecondary,
                    textAlign = TextAlign.Center,
                    lineHeight = 16.sp
                )
            }

            Spacer(Modifier.height(28.dp))

            TextButton(onClick = onOpenSettings) {
                Text(text = "Cambiar Servidor ⚙", color = TextSecondary, fontSize = 12.sp)
            }
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// LOGO MARK
// ─────────────────────────────────────────────────────────────────────────────
@Composable
private fun LogoMark() {
    Box(
        modifier         = Modifier
            .size(60.dp)
            .background(AccentGreenDim, RoundedCornerShape(18.dp)),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text       = "RS",
            fontFamily = InterFont,
            fontWeight = FontWeight.Black,
            fontSize   = 24.sp,
            color      = AccentGreen
        )
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// PANTALLA DE ERROR
// ─────────────────────────────────────────────────────────────────────────────
@Composable
private fun ErrorScreen(
    retryTotalMs: Long,
    onRetryNow: () -> Unit
) {
    var retryCountdown by remember { mutableIntStateOf((retryTotalMs / 1000).toInt()) }

    LaunchedEffect(Unit) {
        retryCountdown = (retryTotalMs / 1000).toInt()
        while (retryCountdown > 0) { delay(1_000L); retryCountdown-- }
    }

    val retryProgress = 1f - retryCountdown / (retryTotalMs / 1000f)

    Box(
        modifier         = Modifier
            .fillMaxSize()
            .background(BgDeep),
        contentAlignment = Alignment.Center
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier            = Modifier
                .fillMaxWidth()
                .padding(horizontal = 36.dp)
        ) {
            Box(
                modifier = Modifier
                    .size(56.dp)
                    .background(Color(0x20EF4444), RoundedCornerShape(16.dp)),
                contentAlignment = Alignment.Center
            ) {
                Text(text = "!", fontSize = 26.sp, color = Color(0xFFEF4444), fontWeight = FontWeight.Bold)
            }

            Spacer(Modifier.height(20.dp))

            Text(
                text       = "Sin conexión",
                fontFamily = InterFont,
                fontWeight = FontWeight.SemiBold,
                fontSize   = 20.sp,
                color      = TextPrimary
            )

            Spacer(Modifier.height(6.dp))

            Text(
                text      = "No se pudo conectar con el servidor de ROM SPORT.\nReintentando en ${retryCountdown}s...",
                fontFamily = InterFont,
                fontWeight = FontWeight.Normal,
                fontSize  = 12.sp,
                color     = TextSecondary,
                textAlign = TextAlign.Center,
                lineHeight = 18.sp
            )

            Spacer(Modifier.height(24.dp))

            // Barra de progreso del reintento
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(2.dp)
                    .clip(RoundedCornerShape(1.dp))
                    .background(DividerColor)
            ) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth(retryProgress)
                        .fillMaxHeight()
                        .background(AccentGreen)
                )
            }

            Spacer(Modifier.height(24.dp))

            // Botón de reintento
            Button(
                onClick = onRetryNow,
                shape   = RoundedCornerShape(10.dp),
                colors  = ButtonDefaults.buttonColors(
                    containerColor = AccentGreen
                ),
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(
                    text       = "Reintentar conexión",
                    fontFamily = InterFont,
                    fontWeight = FontWeight.Bold,
                    color      = Color.Black,
                    fontSize   = 14.sp
                )
            }
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// TOAST "CONECTADO"
// ─────────────────────────────────────────────────────────────────────────────
@Composable
private fun ConnectedToast() {
    Surface(
        shape          = RoundedCornerShape(100.dp),
        color          = BgElevated,
        tonalElevation = 8.dp,
        modifier       = Modifier.padding(bottom = 36.dp)
    ) {
        Row(
            verticalAlignment     = Alignment.CenterVertically,
            modifier              = Modifier.padding(horizontal = 20.dp, vertical = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Box(
                modifier = Modifier
                    .size(7.dp)
                    .background(AccentGreen, CircleShape)
            )
            Text(
                text       = "Servidor conectado",
                fontFamily = InterFont,
                fontWeight = FontWeight.Medium,
                fontSize   = 13.sp,
                color      = TextPrimary
            )
        }
    }
}
