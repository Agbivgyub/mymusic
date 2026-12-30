package com.mymusic.player;

import android.Manifest;
import android.app.Activity;
import android.app.ActivityManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.media.AudioDeviceCallback;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;

/**
 * Единственный экран приложения — WebView с уже готовым плеером.
 * Музыка и рекомендации остаются на компьютере, телефон их только показывает.
 * Скачанные треки открываются без сервера через локальный офлайн-плеер.
 */
public class MainActivity extends Activity {

    private static final int REQ_SETTINGS = 1001;
    private static final int REQ_NOTIFICATIONS = 1002;
    private static final int REQ_STORAGE = 1003;
    private static final int REQ_FILE_CHOOSER = 1004;

    private ValueCallback<Uri[]> filePathCallback;
    private static final long LOAD_TIMEOUT_MS = 25000;

    private static MainActivity current;

    private WebView webView;
    private View errorView;
    private ProgressBar loadingView;
    private TextView errorDetail;
    private TextView errorUrl;
    private Button offlineButton;

    private OfflineStore offlineStore;
    private OfflineDownloader downloader;
    private OfflineServer offlineServer;
    private String offlineBaseUrl;

    private String serverUrl;
    private boolean pageLoaded;
    private boolean timeoutFired;
    private boolean loadFailed;
    private boolean offlinePage;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean downloadsNotifyPending;

    /**
     * Обновляем веб-интерфейс не на каждый прогресс загрузки, а пачкой.
     * Иначе на старом телефоне десятки evaluateJavascript в секунду
     * заметно тормозят WebView.
     */
    private final Runnable downloadsNotify = new Runnable() {
        @Override
        public void run() {
            downloadsNotifyPending = false;
            if (isFinishing() || isDestroyed()) {
                return;
            }
            updateOfflineButton();
            if (webView != null) {
                webView.evaluateJavascript(
                        "window.mymusicDownloadsChanged&&window.mymusicDownloadsChanged()", null);
            }
        }
    };
    private final Runnable loadTimeout = new Runnable() {
        @Override
        public void run() {
            if (!pageLoaded && !isFinishing()) {
                if (!offlinePage && showOfflinePlayer()) {
                    return;
                }
                timeoutFired = true;
                showError(getString(R.string.error_timeout));
            }
        }
    };

    private boolean lastPlaying;
    private boolean resumeAfterBluetooth;
    private boolean ignoreNextPause;
    private boolean audioRouteRegistered;

    /**
     * Наушники отключились — ставим паузу, подключились — продолжаем.
     * AudioDeviceCallback не требует разрешений и реагирует на изменение
     * фактического аудиовыхода (A2DP, BLE, проводные наушники).
     */
    private final AudioDeviceCallback audioRouteCallback = new AudioDeviceCallback() {
        @Override
        public void onAudioDevicesAdded(AudioDeviceInfo[] addedDevices) {
            if (!containsBluetoothAudio(addedDevices)) {
                return;
            }
            handler.removeCallbacks(audioRouteCheck);
            handler.postDelayed(audioRouteCheck, 400);
        }

        @Override
        public void onAudioDevicesRemoved(AudioDeviceInfo[] removedDevices) {
            if (!containsBluetoothAudio(removedDevices)) {
                return;
            }
            handler.removeCallbacks(audioRouteCheck);
            handler.postDelayed(audioRouteCheck, 400);
        }
    };

    private final Runnable audioRouteCheck = new Runnable() {
        @Override
        public void run() {
            evaluateAudioRoute();
        }
    };

    /** Команды из уведомления и с экрана блокировки. */
    static void command(String command, double value) {
        MainActivity activity = current;
        if (activity != null) {
            activity.runCommand(command, value);
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        current = this;

        webView = findViewById(R.id.webview);
        errorView = findViewById(R.id.error);
        loadingView = findViewById(R.id.loading);
        errorDetail = findViewById(R.id.error_detail);
        errorUrl = findViewById(R.id.error_url);
        offlineButton = findViewById(R.id.error_offline);

        requestStoragePermission();
        registerAudioRouteCallback();
        offlineStore = OfflineStore.get(this);
        ensureLocalServer();
        downloader = OfflineDownloader.get(this);
        downloader.setListener(this::onDownloadsChanged);
        // Индексация Music/MyMusic и перенос старых загрузок — в фоне.
        offlineStore.warmUp(this, () -> runOnUiThread(this::onStorageReady));

        Button retry = findViewById(R.id.retry);
        retry.setOnClickListener(view -> loadServer());
        Button settings = findViewById(R.id.error_settings);
        settings.setOnClickListener(view -> openSettings());
        offlineButton.setOnClickListener(view -> {
            if (!showOfflinePlayer()) {
                Toast.makeText(this, R.string.no_downloads, Toast.LENGTH_SHORT).show();
            }
        });
        updateOfflineButton();

        configureWebView();
        requestNotificationPermission();
        loadServer();
    }

    private void onDownloadsChanged() {
        if (downloadsNotifyPending) {
            return;
        }
        downloadsNotifyPending = true;
        handler.postDelayed(downloadsNotify, 400);
    }

    /** Вызывается после фонового сканирования Music/MyMusic. */
    private void onStorageReady() {
        ensureLocalServer();
        updateOfflineButton();
        if (webView != null) {
            webView.evaluateJavascript(
                    "window.mymusicDownloadsChanged&&window.mymusicDownloadsChanged()", null);
        }
    }

    private void ensureLocalServer() {
        try {
            if (offlineServer == null) {
                offlineServer = new OfflineServer(this, offlineStore);
            }
            offlineBaseUrl = offlineServer.start();
        } catch (Exception ignored) {
            // Локальный сервер нужен только для подмешивания файлов в онлайн.
        }
    }

    private void updateOfflineButton() {
        if (offlineButton == null) {
            return;
        }
        int count = offlineStore.doneCount() + offlineStore.videoCount();
        offlineButton.setVisibility(count > 0 ? View.VISIBLE : View.GONE);
        offlineButton.setText(getString(R.string.listen_downloaded, count));
    }

    private void configureWebView() {
        webView.setBackgroundColor(Color.parseColor("#101014"));
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString() + " MyMusicApp/1.0");
        // Старым телефонам лишние окна и формы в WebView не нужны и только
        // расходуют память.
        settings.setSupportMultipleWindows(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSaveFormData(false);
        settings.setGeolocationEnabled(false);

        // Cookie входа должны сохраняться между запусками приложения,
        // иначе после каждого перезапуска придётся входить заново.
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(webView, false);

        webView.addJavascriptInterface(new Bridge(), "MyMusicAndroid");

        // <input type=file> в /requests.html и других страницах: выбор файла.
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (filePathCallback != null) filePathCallback.onReceiveValue(null);
                filePathCallback = callback;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("audio/*");
                intent.putExtra(Intent.EXTRA_MIME_TYPES,
                        new String[]{"audio/*", "application/ogg", "application/octet-stream"});
                try {
                    startActivityForResult(Intent.createChooser(intent, "Выбрать музыку"), REQ_FILE_CHOOSER);
                } catch (Exception ignored) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    return false;
                }
                return true;
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                pageLoaded = false;
                timeoutFired = false;
                loadFailed = false;
                // Новая страница означает, что старый WebView с музыкой выгружен.
                PlaybackService.stop(MainActivity.this);
                loadingView.setVisibility(View.VISIBLE);
                if (!offlinePage) {
                    errorView.setVisibility(View.GONE);
                }
                handler.removeCallbacks(loadTimeout);
                handler.postDelayed(loadTimeout, LOAD_TIMEOUT_MS);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                pageLoaded = true;
                handler.removeCallbacks(loadTimeout);
                loadingView.setVisibility(View.GONE);
                if (!loadFailed) {
                    errorView.setVisibility(View.GONE);
                }
            }

            /**
             * На старых телефонах система может убить процесс WebView из-за
             * нехватки памяти. Без этого обработчика приложение падало.
             */
            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                try {
                    view.destroy();
                } catch (RuntimeException ignored) {
                    // WebView уже мог быть уничтожен.
                }
                if (webView == view) {
                    webView = null;
                }
                if (!isFinishing()) {
                    try {
                        recreate();
                    } catch (RuntimeException ignored) {
                        finish();
                    }
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    loadFailed = true;
                    if (!offlinePage && showOfflinePlayer()) {
                        return;
                    }
                    String description = error.getDescription() == null
                            ? getString(R.string.error_generic)
                            : error.getDescription().toString();
                    showError(description);
                }
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme() == null ? "" : uri.getScheme();
                if (("http".equals(scheme) || "https".equals(scheme))
                        && (isServerUrl(uri) || isOfflineUrl(uri))) {
                    return false;
                }
                if ("http".equals(scheme) || "https".equals(scheme)) {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                    return true;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                    // Нет приложения, которое умеет открывать такие ссылки.
                }
                return true;
            }
        });
    }

    private boolean isOfflineUrl(Uri uri) {
        if (offlineBaseUrl == null) {
            return false;
        }
        return isSameOrigin(uri, Uri.parse(offlineBaseUrl));
    }

    private boolean isServerUrl(Uri uri) {
        return serverUrl != null && isSameOrigin(uri, Uri.parse(serverUrl));
    }

    private static boolean isSameOrigin(Uri uri, Uri origin) {
        String host = uri.getHost();
        if (host == null || origin.getHost() == null) {
            return false;
        }
        if (!host.equalsIgnoreCase(origin.getHost())) {
            return false;
        }
        int port = uri.getPort() == -1 ? defaultPort(uri.getScheme()) : uri.getPort();
        int originPort = origin.getPort() == -1
                ? defaultPort(origin.getScheme()) : origin.getPort();
        return port == originPort;
    }

    private static int defaultPort(String scheme) {
        return "https".equalsIgnoreCase(scheme) ? 443 : 80;
    }

    private void loadServer() {
        serverUrl = Prefs.serverUrl(this);
        offlinePage = false;
        errorView.setVisibility(View.GONE);
        loadingView.setVisibility(View.VISIBLE);
        pageLoaded = false;
        timeoutFired = false;
        loadFailed = false;
        errorUrl.setText(serverUrl);
        updateOfflineButton();
        handler.removeCallbacks(loadTimeout);
        handler.postDelayed(loadTimeout, LOAD_TIMEOUT_MS);
        webView.loadUrl(serverUrl);
    }

    /**
     * Открывает локальный офлайн-плеер со скачанными треками.
     * Возвращает false, если скачанного ещё нет или сервер не запустился.
     */
    private boolean showOfflinePlayer() {
        if (offlinePage) {
            return false;
        }
        if (offlineStore == null
                || offlineStore.doneCount() + offlineStore.videoCount() == 0) {
            return false;
        }
        ensureLocalServer();
        if (offlineBaseUrl == null) {
            return false;
        }
        offlinePage = true;
        errorView.setVisibility(View.GONE);
        loadingView.setVisibility(View.VISIBLE);
        pageLoaded = false;
        timeoutFired = false;
        loadFailed = false;
        handler.removeCallbacks(loadTimeout);
        handler.postDelayed(loadTimeout, LOAD_TIMEOUT_MS);
        webView.loadUrl(offlineBaseUrl + "/");
        Toast.makeText(this, R.string.offline_fallback, Toast.LENGTH_SHORT).show();
        return true;
    }

    private void showError(String detail) {
        handler.removeCallbacks(loadTimeout);
        loadingView.setVisibility(View.GONE);
        errorDetail.setText(detail);
        errorUrl.setText(serverUrl);
        updateOfflineButton();
        errorView.setVisibility(View.VISIBLE);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!Prefs.bluetoothAuto(this)) {
            resumeAfterBluetooth = false;
            ignoreNextPause = false;
        }
        if (offlineStore == null || OfflineStore.needsReload(this)
                || OfflineStore.get(this) != offlineStore) {
            reloadStorage();
        }
        if (offlinePage && offlineStore != null && offlineStore.doneCount() == 0) {
            // Скачанное удалили из настроек — офлайн-плееру больше нечего показывать.
            loadServer();
        } else {
            updateOfflineButton();
        }
    }

    private void openSettings() {
        startActivityForResult(new Intent(this, SettingsActivity.class), REQ_SETTINGS);
    }

    private void openAppearanceSettings() {
        if (webView == null) {
            openSettings();
            return;
        }
        String script = "(function(){"
                + "try{"
                + "var btn=document.getElementById('appearance-btn');"
                + "if(btn){btn.click(); return 'ok';}"
                + "if(window.mymusicOpenAppearance){window.mymusicOpenAppearance(); return 'ok';}"
                + "return 'no';"
                + "}catch(e){return 'err';}"
                + "})()";
        webView.evaluateJavascript(script, value -> {
            String v = value == null ? "" : value.replace("\"", "");
            if (!"ok".equals(v)) {
                // Если веб-UI недоступен (например офлайн-экран без модалки),
                // открываем нативные настройки приложения.
                openSettings();
            }
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_FILE_CHOOSER) {
            if (filePathCallback != null) {
                Uri[] results = null;
                if (resultCode == RESULT_OK && data != null) {
                    if (data.getClipData() != null) {
                        android.content.ClipData clip = data.getClipData();
                        results = new Uri[clip.getItemCount()];
                        for (int i = 0; i < clip.getItemCount(); i++) {
                            results[i] = clip.getItemAt(i).getUri();
                        }
                    } else if (data.getData() != null) {
                        results = new Uri[]{data.getData()};
                    } else if (data.getDataString() != null) {
                        results = new Uri[]{Uri.parse(data.getDataString())};
                    }
                }
                filePathCallback.onReceiveValue(results);
                filePathCallback = null;
            }
            return;
        }
        if (requestCode == REQ_SETTINGS && resultCode == RESULT_FIRST_USER) {
            // Из нативного экрана настроек вернулись к темам.
            openAppearanceSettings();
            return;
        }
        if (requestCode == REQ_SETTINGS && resultCode == RESULT_OK) {
            String url = Prefs.serverUrl(this);
            if (offlinePage || !url.equals(serverUrl)) {
                loadServer();
            }
        }
    }

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, REQ_NOTIFICATIONS);
        }
    }

    /**
     * Android 9: запись в общую Music. Android 10–12: чтение файлов из Music.
     * Android 13+: отдельное разрешение на аудио (READ_MEDIA_AUDIO).
     * Запись в Music на новых версиях по-прежнему требует «Все файлы».
     */
    private void requestStoragePermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission("android.permission.READ_MEDIA_AUDIO")
                    != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{"android.permission.READ_MEDIA_AUDIO"}, REQ_STORAGE);
            }
        } else if (Build.VERSION.SDK_INT >= 29) {
            if (checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
                    != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{
                        Manifest.permission.READ_EXTERNAL_STORAGE}, REQ_STORAGE);
            }
        } else if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{
                    Manifest.permission.WRITE_EXTERNAL_STORAGE,
                    Manifest.permission.READ_EXTERNAL_STORAGE}, REQ_STORAGE);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_STORAGE) {
            // Разрешение могло сменить папку — сначала пересоздаём хранилище,
            // затем индексируем Music в фоне (на больших библиотеках это долго).
            reloadStorage();
            if (offlineStore != null) {
                offlineStore.refreshLocalAsync(this, added -> runOnUiThread(() -> {
                    updateOfflineButton();
                    if (webView != null) {
                        webView.evaluateJavascript(
                                "window.mymusicDownloadsChanged&&window.mymusicDownloadsChanged()",
                                null);
                        if (added > 0 && offlinePage) {
                            webView.reload();
                        }
                    }
                }));
            }
        }
    }

    private void registerAudioRouteCallback() {
        if (audioRouteRegistered) {
            return;
        }
        AudioManager manager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (manager == null) {
            return;
        }
        try {
            manager.registerAudioDeviceCallback(audioRouteCallback, handler);
            audioRouteRegistered = true;
        } catch (RuntimeException ignored) {
            // Не критично: музыка просто не будет автоматически ставиться на паузу.
        }
    }

    private void evaluateAudioRoute() {
        if (!Prefs.bluetoothAuto(this)) {
            resumeAfterBluetooth = false;
            ignoreNextPause = false;
            return;
        }
        if (!hasBluetoothAudio()) {
            if (lastPlaying) {
                resumeAfterBluetooth = true;
                ignoreNextPause = true;
                runCommand("pause", 0);
            }
        } else if (resumeAfterBluetooth) {
            resumeAfterBluetooth = false;
            runCommand("play", 0);
        }
    }

    private static boolean containsBluetoothAudio(AudioDeviceInfo[] devices) {
        if (devices == null) {
            return false;
        }
        for (AudioDeviceInfo device : devices) {
            if (isBluetoothAudio(device)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isBluetoothAudio(AudioDeviceInfo device) {
        int type = device.getType();
        if (type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
                || type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO) {
            return true;
        }
        return Build.VERSION.SDK_INT >= 31
                && (type == AudioDeviceInfo.TYPE_BLE_HEADSET
                || type == AudioDeviceInfo.TYPE_BLE_SPEAKER);
    }

    private boolean hasBluetoothAudio() {
        AudioManager manager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (manager == null) {
            return false;
        }
        try {
            return containsBluetoothAudio(manager.getDevices(AudioManager.GET_DEVICES_OUTPUTS));
        } catch (RuntimeException error) {
            return false;
        }
    }

    /** Пересоздаёт хранилище, если папка Music стала доступна. */
    private void reloadStorage() {
        if (!OfflineDownloader.resetIfIdle()) {
            return;
        }
        // Если SettingsActivity уже успела создать хранилище в новой папке,
        // не пересоздаём его повторно — просто подхватываем новый объект.
        if (OfflineStore.needsReload(this)) {
            OfflineStore.reset();
        }
        boolean wasOffline = offlinePage;
        if (offlineServer != null) {
            offlineServer.stop();
            offlineServer = null;
        }
        if (wasOffline) {
            offlinePage = false;
        }
        offlineStore = OfflineStore.get(this);
        offlineBaseUrl = null;
        ensureLocalServer();
        downloader = OfflineDownloader.get(this);
        downloader.setListener(this::onDownloadsChanged);
        offlineStore.warmUp(this, () -> runOnUiThread(this::onStorageReady));
        updateOfflineButton();
        if (wasOffline && !showOfflinePlayer()) {
            loadServer();
        }
    }

    @Override
    public void onBackPressed() {
        if (webView == null) {
            super.onBackPressed();
            return;
        }
        webView.evaluateJavascript(
                "(function(){try{return !!(window.mymusicHandleBack&&window.mymusicHandleBack());}"
                        + "catch(e){return false;}})()",
                value -> {
                    if ("true".equals(value)) {
                        return;
                    }
                    if (webView.canGoBack()) {
                        webView.goBack();
                    } else {
                        // Музыка продолжает играть в фоне, приложение сворачивается.
                        moveTaskToBack(true);
                    }
                });
    }

    @Override
    protected void onPause() {
        super.onPause();
        try {
            CookieManager.getInstance().flush();
        } catch (RuntimeException ignored) {
            // ignore
        }
    }

    /** Освобождаем память WebView, когда система просит — важно для старых телефонов. */
    @Override
    public void onTrimMemory(int level) {
        super.onTrimMemory(level);
        if (webView != null && level >= TRIM_MEMORY_RUNNING_LOW) {
            try {
                webView.freeMemory();
            } catch (RuntimeException ignored) {
                // ignore
            }
        }
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(loadTimeout);
        handler.removeCallbacks(audioRouteCheck);
        handler.removeCallbacks(downloadsNotify);
        downloadsNotifyPending = false;
        if (audioRouteRegistered) {
            AudioManager manager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
            if (manager != null) {
                manager.unregisterAudioDeviceCallback(audioRouteCallback);
            }
            audioRouteRegistered = false;
        }
        if (downloader != null) {
            downloader.setListener(null);
        }
        if (offlineServer != null) {
            offlineServer.stop();
            offlineServer = null;
        }
        if (isFinishing()) {
            PlaybackService.stop(this);
        }
        if (webView != null) {
            webView.removeJavascriptInterface("MyMusicAndroid");
            webView.destroy();
            webView = null;
        }
        if (current == this) {
            current = null;
        }
        super.onDestroy();
    }

    private void runCommand(String command, double value) {
        runOnUiThread(() -> {
            if (webView == null) {
                return;
            }
            String script = "window.mymusicCommand&&window.mymusicCommand("
                    + JSONObject.quote(command) + "," + value + ")";
            webView.evaluateJavascript(script, null);
        });
    }

    /** Мост между веб-плеером и Android. */
    private class Bridge {
        @JavascriptInterface
        public void openSettings() {
            runOnUiThread(MainActivity.this::openAppearanceSettings);
        }

        /** Тема и акцент из плеера — чтобы нативные настройки были того же цвета. */
        @JavascriptInterface
        public void setAppearance(String theme, String accent) {
            Prefs.setAppearance(MainActivity.this, theme, accent);
        }

        /** Системные настройки: сервер, скачанное, Bluetooth, обновления. */
        @JavascriptInterface
        public void openNativeSettings() {
            runOnUiThread(MainActivity.this::openSettings);
        }

        @JavascriptInterface
        public void openOnline() {
            runOnUiThread(MainActivity.this::loadServer);
        }

        @JavascriptInterface
        public void openOffline() {
            runOnUiThread(() -> {
                if (!showOfflinePlayer()) {
                    Toast.makeText(MainActivity.this, R.string.no_downloads, Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface
        public boolean isOffline() {
            return offlinePage;
        }

        @JavascriptInterface
        public boolean hasDownloads() {
            return offlineStore != null
                    && offlineStore.doneCount() + offlineStore.videoCount() > 0;
        }

        /**
         * Подсказка веб-интерфейсу: устройство слабое (мало RAM/ядер).
         * На таких телефонах отключаем тяжёлые blur-эффекты и анимации.
         */
        @JavascriptInterface
        public boolean isLowEnd() {
            try {
                ActivityManager manager =
                        (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
                if (manager != null && manager.isLowRamDevice()) {
                    return true;
                }
                int cores = Runtime.getRuntime().availableProcessors();
                long maxMb = Runtime.getRuntime().maxMemory() / (1024 * 1024);
                return cores <= 4 && maxMb <= 192;
            } catch (RuntimeException error) {
                return false;
            }
        }

        @JavascriptInterface
        public String getDownloads() {
            return offlineStore == null ? "{\"tracks\":{},\"count\":0,\"bytes\":0}"
                    : offlineStore.statusJson();
        }

        @JavascriptInterface
        public void downloadTrack(String json) {
            try {
                JSONObject track = new JSONObject(json);
                // CookieManager надёжно читается на UI-потоке; вызовы моста
                // приходят из фонового потока WebView.
                runOnUiThread(() -> downloader.download(track));
            } catch (Exception ignored) {
                // Некорректные данные из интерфейса — просто пропускаем.
            }
        }

        @JavascriptInterface
        public void downloadTracks(String json) {
            try {
                JSONArray tracks = new JSONArray(json);
                runOnUiThread(() -> downloader.downloadAll(tracks));
            } catch (Exception ignored) {
                // ignore
            }
        }

        @JavascriptInterface
        public void removeDownload(long id) {
            if (downloader != null) {
                downloader.remove(id);
            }
        }

        @JavascriptInterface
        public void downloadVideo(String json) {
            try {
                JSONObject video = new JSONObject(json);
                runOnUiThread(() -> downloader.downloadVideo(video));
            } catch (Exception ignored) {
                // Некорректные данные из интерфейса — просто пропускаем.
            }
        }

        @JavascriptInterface
        public void removeVideoDownload(long id) {
            if (downloader != null) {
                downloader.removeVideo(id);
            }
        }

        @JavascriptInterface
        public void removeAllDownloads() {
            if (downloader != null) {
                downloader.removeAll();
            }
        }

        @JavascriptInterface
        public String getLikedDirty() {
            return offlineStore == null ? "[]" : offlineStore.likedDirtyJson();
        }

        @JavascriptInterface
        public void clearLikedDirty(String idsJson) {
            if (offlineStore != null) offlineStore.clearLikedDirty(idsJson);
        }

        @JavascriptInterface
        public String getOfflineLikedIds() {
            return offlineStore == null ? "[]" : offlineStore.likedIdsJson();
        }

        @JavascriptInterface
        public void applyServerLikedIds(String idsJson) {
            if (offlineStore != null) offlineStore.applyServerLikedIds(idsJson);
        }

        @JavascriptInterface
        public void setOfflineLiked(long id, boolean liked) {
            // Обновление локального офлайн-хранилища из онлайн-режима (не dirty).
            if (offlineStore != null) offlineStore.setLiked(id, liked, false);
        }

        @JavascriptInterface
        public void setOfflineDisliked(long id, boolean disliked) {
            if (offlineStore != null) offlineStore.setDisliked(id, disliked, false);
        }

        @JavascriptInterface
        public String getDislikedDirty() {
            return offlineStore == null ? "[]" : offlineStore.dislikedDirtyJson();
        }

        @JavascriptInterface
        public void clearDislikedDirty(String idsJson) {
            if (offlineStore != null) offlineStore.clearDislikedDirty(idsJson);
        }

        @JavascriptInterface
        public String getOfflineDislikedIds() {
            return offlineStore == null ? "[]" : offlineStore.dislikedIdsJson();
        }

        @JavascriptInterface
        public void applyServerDislikedIds(String idsJson) {
            if (offlineStore != null) offlineStore.applyServerDislikedIds(idsJson);
        }

        @JavascriptInterface
        public String getLocalTracks() {
            ensureLocalServer();
            return offlineStore == null || offlineBaseUrl == null ? "[]"
                    : offlineStore.localTracksJson(offlineBaseUrl);
        }

        @JavascriptInterface
        public void setLocalLiked(long id, boolean liked) {
            if (offlineStore != null) offlineStore.setLiked(id, liked, false);
        }

        @JavascriptInterface
        public void setLocalDisliked(long id, boolean disliked) {
            if (offlineStore != null) offlineStore.setDisliked(id, disliked, false);
        }

        @JavascriptInterface
        public void recordLocalPlay(long id, boolean finish, boolean completed) {
            if (offlineStore == null) return;
            if (finish) offlineStore.finishPlay(id, completed);
            else offlineStore.recordPlay(id);
        }

        @JavascriptInterface
        public void recordLocalSkip(long id) {
            if (offlineStore != null) offlineStore.recordSkip(id);
        }

        @JavascriptInterface
        public void updatePlayback(boolean playing, String title, String artist, String cover,
                                   double duration, double position, boolean hasTrack,
                                   boolean liked) {
            final long durationMs = Math.round(duration * 1000.0);
            final long positionMs = Math.round(position * 1000.0);
            runOnUiThread(() -> {
                lastPlaying = playing;
                if (playing) {
                    // Пользователь сам включил музыку — на reconnect не навязываемся.
                    resumeAfterBluetooth = false;
                    ignoreNextPause = false;
                } else if (ignoreNextPause) {
                    // Это наша собственная пауза из-за отключения наушников.
                    ignoreNextPause = false;
                } else {
                    // Пользователь поставил паузу вручную.
                    resumeAfterBluetooth = false;
                }
                PlaybackService.update(
                        MainActivity.this, playing, title, artist, cover,
                        durationMs, positionMs, hasTrack, liked);
            });
        }

        @JavascriptInterface
        public void toast(String message) {
            runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_SHORT).show());
        }

        /**
         * Открыть страницу запросов на скачивание с подтверждением
         * (между пользователями + добавить на главный сервер).
         */
        @JavascriptInterface
        public void openRequests() {
            runOnUiThread(() -> {
                if (webView == null) return;
                if (offlinePage) {
                    Toast.makeText(MainActivity.this, R.string.requests_need_server,
                            Toast.LENGTH_SHORT).show();
                    return;
                }
                if (serverUrl == null || serverUrl.isEmpty()) {
                    Toast.makeText(MainActivity.this, R.string.requests_need_server,
                            Toast.LENGTH_SHORT).show();
                    return;
                }
                String base = serverUrl;
                while (base.endsWith("/")) base = base.substring(0, base.length() - 1);
                webView.loadUrl(base + "/requests.html");
            });
        }

        /**
         * Запрос добавить скачанный трек на главный сервер (своя офлайн-фонотека).
         * json: {"id":N,"title":...,"artist":...,"album":...,"note":...}. Асинхронно.
         */
        @JavascriptInterface
        public boolean requestAddToServer(String json) {
            try {
                org.json.JSONObject track = new org.json.JSONObject(json == null ? "{}" : json);
                long id = track.optLong("id", track.optLong("track_id", 0));
                if (id == 0) return false;
                String base = serverUrl == null ? "" : serverUrl;
                while (base.endsWith("/")) base = base.substring(0, base.length() - 1);
                if (base.isEmpty()) return false;
                LibraryRequester.requestAddToServer(
                        MainActivity.this, offlineStore, base, id,
                        track.optString("title", ""), track.optString("artist", ""),
                        track.optString("album", ""), track.optString("note", ""),
                        track.optString("download_token", ""),
                        (ok, message, response) -> runOnUiThread(() ->
                                Toast.makeText(MainActivity.this, message, Toast.LENGTH_LONG).show()));
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }

        /**
         * Сохраняет готовый аудиофайл с сервера в офлайн-папку приложения.
         * Доступно всем профилям: файл остаётся на устройстве пользователя,
         * в общую фонотеку сервера он не добавляется.
         */
        @JavascriptInterface
        public boolean saveYoutubeAudio(String url, String filename) {
            if (url == null || url.isEmpty()) {
                return false;
            }
            final String address = url;
            final String name = safeAudioName(filename);
            runOnUiThread(() -> {
                String cookie = "";
                try {
                    String value = CookieManager.getInstance().getCookie(address);
                    if (value != null) {
                        cookie = value;
                    }
                } catch (RuntimeException ignored) {
                    // Без cookie сервер ответит 401 — покажем ошибку.
                }
                final String cookieHeader = cookie;
                Thread thread = new Thread(
                        () -> downloadYoutubeFile(address, name, cookieHeader),
                        "mymusic-youtube-save");
                thread.setDaemon(true);
                thread.start();
            });
            return true;
        }
    }

    /** Имя файла без путей и опасных символов, с безопасным расширением. */
    private static String safeAudioName(String filename) {
        String value = filename == null ? "" : new File(filename).getName();
        value = value.replaceAll("[\\\\/:*?\"<>|\\x00-\\x1f]", "_").trim();
        if (value.isEmpty()) {
            value = "youtube-audio";
        }
        int dot = value.lastIndexOf('.');
        String extension = dot > 0 ? value.substring(dot) : "";
        String stem = dot > 0 ? value.substring(0, dot) : value;
        if (stem.length() > 100) {
            stem = stem.substring(0, 100).trim();
        }
        if (stem.isEmpty()) {
            stem = "youtube-audio";
        }
        String lower = extension.toLowerCase(Locale.ROOT);
        if (!(lower.equals(".mp3") || lower.equals(".m4a") || lower.equals(".aac")
                || lower.equals(".opus") || lower.equals(".ogg") || lower.equals(".oga")
                || lower.equals(".flac") || lower.equals(".wav") || lower.equals(".webm")
                || lower.equals(".zip"))) {
            extension = ".mp3";
        }
        return stem + extension;
    }

    private static File uniqueAudioFile(File dir, String filename) {
        File target = new File(dir, filename);
        if (!target.exists()) {
            return target;
        }
        int dot = filename.lastIndexOf('.');
        String stem = dot > 0 ? filename.substring(0, dot) : filename;
        String extension = dot > 0 ? filename.substring(dot) : "";
        int counter = 2;
        while (true) {
            target = new File(dir, stem + " (" + counter + ")" + extension);
            if (!target.exists()) {
                return target;
            }
            counter += 1;
        }
    }

    /**
     * Качает файл YouTube в папку офлайн-хранилища. Работает в фоновом потоке;
     * после завершения просит OfflineStore проиндексировать новый файл.
     */
    private void downloadYoutubeFile(String address, String filename, String cookie) {
        File dir = new File(offlineStore == null
                ? getFilesDir().getAbsolutePath()
                : offlineStore.downloadPath());
        if (!dir.exists() && !dir.mkdirs()) {
            toastOnUi("Не удалось создать папку для скачивания");
            return;
        }
        File part = new File(dir, "." + System.currentTimeMillis() + ".yt.part");
        File target = uniqueAudioFile(dir, filename);
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(address).openConnection();
            connection.setConnectTimeout(20000);
            connection.setReadTimeout(120000);
            connection.setInstanceFollowRedirects(true);
            if (cookie != null && !cookie.isEmpty()) {
                connection.setRequestProperty("Cookie", cookie);
            }
            if (connection.getResponseCode() != HttpURLConnection.HTTP_OK) {
                throw new IOException("HTTP " + connection.getResponseCode());
            }
            try (InputStream input = connection.getInputStream();
                 OutputStream output = new FileOutputStream(part)) {
                byte[] buffer = new byte[64 * 1024];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    output.write(buffer, 0, read);
                }
            }
            if (part.length() < 1024) {
                throw new IOException("файл пустой");
            }
            if (!part.renameTo(target)) {
                // На некоторых прошивках rename не работает между каталогами.
                try (InputStream input = new FileInputStream(part);
                     OutputStream output = new FileOutputStream(target)) {
                    byte[] buffer = new byte[64 * 1024];
                    int read;
                    while ((read = input.read(buffer)) != -1) {
                        output.write(buffer, 0, read);
                    }
                }
                //noinspection ResultOfMethodCallIgnored
                part.delete();
            }

            final String savedName = target.getName();
            final int extracted = maybeExtractZip(target, dir);
            if (offlineStore != null) {
                final String msg = extracted > 0
                        ? "Сохранено треков из плейлиста: " + extracted
                        : "Сохранено в офлайн: " + savedName;
                offlineStore.refreshLocalAsync(this, added -> toastOnUi(msg));
            } else {
                toastOnUi(extracted > 0
                        ? "Сохранено треков: " + extracted
                        : "Сохранено: " + savedName);
            }
        } catch (Exception error) {
            //noinspection ResultOfMethodCallIgnored
            part.delete();
            final String message = error.getMessage();
            toastOnUi("Не удалось сохранить файл"
                    + (message == null || message.isEmpty() ? "" : ": " + message));
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    /**
     * Если это ZIP с треками плейлиста — распаковывает аудио в папку и удаляет
     * архив. Возвращает число распакованных файлов (0 если это не ZIP).
     */
    private static int maybeExtractZip(File file, File dir) {
        String name = file.getName().toLowerCase(Locale.ROOT);
        if (!name.endsWith(".zip")) {
            return 0;
        }
        int count = 0;
        try (java.util.zip.ZipInputStream zin = new java.util.zip.ZipInputStream(
                new java.io.BufferedInputStream(new FileInputStream(file)))) {
            java.util.zip.ZipEntry entry;
            byte[] buffer = new byte[64 * 1024];
            while ((entry = zin.getNextEntry()) != null) {
                if (entry.isDirectory()) {
                    zin.closeEntry();
                    continue;
                }
                String entryName = safeAudioName(new File(entry.getName()).getName());
                String lower = entryName.toLowerCase(Locale.ROOT);
                if (!(lower.endsWith(".mp3") || lower.endsWith(".m4a") || lower.endsWith(".aac")
                        || lower.endsWith(".opus") || lower.endsWith(".ogg") || lower.endsWith(".oga")
                        || lower.endsWith(".flac") || lower.endsWith(".wav") || lower.endsWith(".webm"))) {
                    zin.closeEntry();
                    continue;
                }
                File out = uniqueAudioFile(dir, entryName);
                try (OutputStream output = new FileOutputStream(out)) {
                    int read;
                    while ((read = zin.read(buffer)) != -1) {
                        output.write(buffer, 0, read);
                    }
                }
                if (out.length() > 1024) {
                    count++;
                } else {
                    //noinspection ResultOfMethodCallIgnored
                    out.delete();
                }
                zin.closeEntry();
            }
        } catch (Exception ignored) {
            return count;
        }
        if (count > 0) {
            //noinspection ResultOfMethodCallIgnored
            file.delete();
        }
        return count;
    }

    private void toastOnUi(String message) {
        runOnUiThread(() -> Toast.makeText(
                MainActivity.this, message, Toast.LENGTH_LONG).show());
    }
}
