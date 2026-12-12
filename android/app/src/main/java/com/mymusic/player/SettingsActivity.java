package com.mymusic.player;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;

/** Экран с адресом сервера и управлением скачанными треками. */
public class SettingsActivity extends Activity {

    private static final int REQ_STORAGE = 2001;

    private EditText urlInput;
    private TextView status;
    private Button checkButton;
    private TextView downloadsStatus;
    private Button clearDownloadsButton;
    private TextView downloadsPath;
    private TextView storageHint;
    private Button storageButton;
    private Button refreshLocalButton;
    private Switch bluetoothSwitch;
    private TextView batteryStatus;
    private Button batteryButton;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);

        urlInput = findViewById(R.id.url_input);
        status = findViewById(R.id.status);
        checkButton = findViewById(R.id.check);
        downloadsStatus = findViewById(R.id.downloads_status);
        clearDownloadsButton = findViewById(R.id.clear_downloads);
        downloadsPath = findViewById(R.id.downloads_path);
        storageHint = findViewById(R.id.storage_hint);
        storageButton = findViewById(R.id.storage_access);
        refreshLocalButton = findViewById(R.id.refresh_local);
        bluetoothSwitch = findViewById(R.id.bluetooth_auto);
        batteryStatus = findViewById(R.id.battery_status);
        batteryButton = findViewById(R.id.battery);

        urlInput.setText(Prefs.serverUrl(this));
        urlInput.setSelection(urlInput.getText().length());

        findViewById(R.id.back).setOnClickListener(view -> finish());
        findViewById(R.id.reset).setOnClickListener(view -> {
            urlInput.setText(Prefs.DEFAULT_SERVER);
            urlInput.setSelection(urlInput.getText().length());
            setStatus("", false);
        });
        findViewById(R.id.save).setOnClickListener(view -> save());
        checkButton.setOnClickListener(view -> checkConnection());
        clearDownloadsButton.setOnClickListener(view -> confirmClearDownloads());
        storageButton.setOnClickListener(view -> requestStorageAccess());
        refreshLocalButton.setOnClickListener(view -> refreshLocal());
        downloadsPath.setOnClickListener(view -> copyDownloadPath());
        batteryButton.setOnClickListener(view -> requestBatteryExemption());
        bluetoothSwitch.setChecked(Prefs.bluetoothAuto(this));
        bluetoothSwitch.setOnCheckedChangeListener(
                (button, checked) -> Prefs.setBluetoothAuto(this, checked));
        // После фонового сканирования Music обновим счётчик скачанного.
        OfflineStore.get(this).warmUp(this, () -> runOnUiThread(this::updateDownloads));

        urlInput.setOnEditorActionListener((view, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                save();
                return true;
            }
            return false;
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        // Пользователь мог выдать доступ к Music в системных настройках.
        if (OfflineStore.needsReload(this)) {
            reloadStorage();
        }
        updateDownloads();
        updateBatteryStatus();
    }

    private void reloadStorage() {
        if (OfflineDownloader.resetIfIdle()) {
            OfflineStore.reset();
        }
    }

    private void requestStorageAccess() {
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                startActivity(new Intent(
                        Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception error) {
                try {
                    startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
                } catch (Exception ignored) {
                    setStatus(getString(R.string.storage_unavailable), true);
                }
            }
        } else if (Build.VERSION.SDK_INT <= 28) {
            requestPermissions(new String[]{
                    Manifest.permission.WRITE_EXTERNAL_STORAGE,
                    Manifest.permission.READ_EXTERNAL_STORAGE}, REQ_STORAGE);
        } else {
            setStatus(getString(R.string.storage_unavailable), true);
        }
    }

    private void refreshLocal() {
        if (!hasReadPermission()) {
            requestReadPermission();
            return;
        }
        refreshLocalButton.setEnabled(false);
        // Сканирование Music может занять секунды — не подвешиваем интерфейс.
        OfflineStore.get(this).refreshLocalAsync(this, added -> runOnUiThread(() -> {
            if (isFinishing()) {
                return;
            }
            refreshLocalButton.setEnabled(true);
            Toast.makeText(this,
                    added > 0 ? getString(R.string.refresh_local_done, added)
                            : getString(R.string.refresh_local_empty),
                    Toast.LENGTH_SHORT).show();
            updateDownloads();
        }));
    }

    private boolean hasReadPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            return checkSelfPermission("android.permission.READ_MEDIA_AUDIO")
                    == PackageManager.PERMISSION_GRANTED;
        }
        if (Build.VERSION.SDK_INT >= 29) {
            return checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                == PackageManager.PERMISSION_GRANTED;
    }

    private void requestReadPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{"android.permission.READ_MEDIA_AUDIO"}, REQ_STORAGE);
        } else if (Build.VERSION.SDK_INT >= 29) {
            requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE}, REQ_STORAGE);
        } else {
            requestPermissions(new String[]{
                    Manifest.permission.WRITE_EXTERNAL_STORAGE,
                    Manifest.permission.READ_EXTERNAL_STORAGE}, REQ_STORAGE);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_STORAGE) {
            reloadStorage();
            if (hasReadPermission()) {
                refreshLocal();
            } else {
                Toast.makeText(this, R.string.storage_unavailable, Toast.LENGTH_SHORT).show();
            }
            updateDownloads();
        }
    }

    private void copyDownloadPath() {
        OfflineStore store = OfflineStore.get(this);
        ClipboardManager clipboard = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (clipboard != null) {
            clipboard.setPrimaryClip(ClipData.newPlainText("MyMusic", store.downloadPath()));
            Toast.makeText(this, R.string.path_copied, Toast.LENGTH_SHORT).show();
        }
    }

    private boolean batteryExempt() {
        PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
        return power != null && power.isIgnoringBatteryOptimizations(getPackageName());
    }

    private void updateBatteryStatus() {
        boolean ok = batteryExempt();
        batteryStatus.setText(ok ? R.string.battery_ok : R.string.battery_hint);
        batteryStatus.setTextColor(Color.parseColor(ok ? "#8fe3a8" : "#8f8fa3"));
        batteryButton.setText(ok ? R.string.battery_change : R.string.battery_allow);
    }

    private void requestBatteryExemption() {
        if (batteryExempt()) {
            setStatus(getString(R.string.battery_ok), false);
            return;
        }
        try {
            Intent intent = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception error) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignored) {
                setStatus(getString(R.string.battery_unavailable), true);
            }
        }
    }

    private void updateDownloads() {
        OfflineStore store = OfflineStore.get(this);
        int count = store.doneCount();
        long bytes = store.doneBytes();
        downloadsPath.setText(store.downloadPath());
        if (count == 0) {
            downloadsStatus.setText(R.string.downloads_empty);
        } else {
            downloadsStatus.setText(getString(R.string.downloads_count,
                    count, pluralTracks(count), formatSize(bytes)));
        }
        clearDownloadsButton.setEnabled(count > 0);

        boolean publicStorage = store.isPublicStorage();
        boolean canAsk = Build.VERSION.SDK_INT <= 28 || Build.VERSION.SDK_INT >= 30;
        storageHint.setVisibility(publicStorage ? View.GONE : View.VISIBLE);
        storageButton.setVisibility(publicStorage || !canAsk ? View.GONE : View.VISIBLE);
    }

    private void confirmClearDownloads() {
        new AlertDialog.Builder(this)
                .setTitle(R.string.clear_downloads_title)
                .setMessage(R.string.clear_downloads_message)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.clear, (dialog, which) -> {
                    OfflineDownloader.get(this).removeAll();
                    updateDownloads();
                    setStatus(getString(R.string.downloads_cleared), false);
                })
                .show();
    }

    private static String pluralTracks(int count) {
        int mod10 = count % 10;
        int mod100 = count % 100;
        if (mod10 == 1 && mod100 != 11) {
            return "трек";
        }
        if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
            return "трека";
        }
        return "треков";
    }

    private static String formatSize(long bytes) {
        if (bytes <= 0) {
            return "0 МБ";
        }
        double megabytes = bytes / (1024.0 * 1024.0);
        if (megabytes < 1) {
            return String.format(Locale.US, "%.1f МБ", megabytes);
        }
        if (megabytes < 1024) {
            return String.format(Locale.US, "%.0f МБ", megabytes);
        }
        return String.format(Locale.US, "%.1f ГБ", megabytes / 1024.0);
    }

    private void save() {
        String url = Prefs.normalize(urlInput.getText().toString());
        if (!isValid(url)) {
            setStatus(getString(R.string.error_bad_address), true);
            return;
        }
        Prefs.setServerUrl(this, url);
        setResult(RESULT_OK);
        finish();
    }

    private boolean isValid(String url) {
        try {
            Uri uri = Uri.parse(url);
            String host = uri.getHost();
            String scheme = uri.getScheme();
            return host != null && !host.isEmpty()
                    && ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme));
        } catch (Exception error) {
            return false;
        }
    }

    private void checkConnection() {
        String url = Prefs.normalize(urlInput.getText().toString());
        if (!isValid(url)) {
            setStatus(getString(R.string.error_bad_address), true);
            return;
        }
        setStatus(getString(R.string.checking), false);
        checkButton.setEnabled(false);

        new Thread(() -> {
            int code = 0;
            HttpURLConnection connection = null;
            try {
                connection = (HttpURLConnection) new URL(url + "/api/scan").openConnection();
                connection.setRequestMethod("GET");
                connection.setConnectTimeout(5000);
                connection.setReadTimeout(6000);
                connection.setRequestProperty("Accept", "application/json");
                code = connection.getResponseCode();
            } catch (IOException | RuntimeException error) {
                code = 0;
            } finally {
                if (connection != null) {
                    connection.disconnect();
                }
            }
            final int result = code;
            final boolean ok = result >= 200 && result < 500;
            final boolean login = result == 401 || result == 403;
            runOnUiThread(() -> {
                if (isFinishing()) {
                    return;
                }
                checkButton.setEnabled(true);
                if (ok && login) {
                    setStatus(getString(R.string.server_ok_login), false);
                } else {
                    setStatus(getString(ok ? R.string.server_ok : R.string.server_fail), !ok);
                }
            });
        }, "mymusic-check").start();
    }

    private void setStatus(String text, boolean error) {
        status.setText(text);
        status.setTextColor(error ? Color.parseColor("#ff8a8a") : Color.parseColor("#8f8fa3"));
        status.setVisibility(text.isEmpty() ? View.GONE : View.VISIBLE);
    }
}
