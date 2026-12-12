package com.mymusic.player;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.MediaMetadata;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.webkit.CookieManager;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Держит воспроизведение живым в фоне и показывает уведомление
 * с обложкой и кнопками. Само аудио играет WebView; служба только
 * не даёт системе усыпить процесс и принимает команды с экрана блокировки.
 */
public class PlaybackService extends Service {

    private static final String CHANNEL_ID = "playback";
    private static final int NOTIFICATION_ID = 42;

    private static final String ACTION_UPDATE = "com.mymusic.player.UPDATE";
    private static final String ACTION_TOGGLE = "com.mymusic.player.TOGGLE";
    private static final String ACTION_NEXT = "com.mymusic.player.NEXT";
    private static final String ACTION_PREV = "com.mymusic.player.PREV";
    private static final String ACTION_LIKE = "com.mymusic.player.LIKE";

    private static volatile boolean running;

    private MediaSession session;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private boolean playing;
    private boolean hasTrack;
    private boolean liked;
    private String title = "";
    private String artist = "";
    private String coverUrl = "";
    private long durationMs;
    private long positionMs;

    private Bitmap artwork;
    private String artworkUrl = "";
    private boolean hasState;
    private String lastSignature = "";
    private boolean foregroundStarted;
    private long lastPositionSync;

    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    public static void update(Context context, boolean playing, String title, String artist,
                              String coverUrl, long durationMs, long positionMs, boolean hasTrack,
                              boolean liked) {
        Intent intent = new Intent(context, PlaybackService.class)
                .setAction(ACTION_UPDATE)
                .putExtra("playing", playing)
                .putExtra("title", title == null ? "" : title)
                .putExtra("artist", artist == null ? "" : artist)
                .putExtra("cover", coverUrl == null ? "" : coverUrl)
                .putExtra("duration", durationMs)
                .putExtra("position", positionMs)
                .putExtra("hasTrack", hasTrack)
                .putExtra("liked", liked);

        if (playing && !running) {
            if (Build.VERSION.SDK_INT >= 26) {
                try {
                    context.startForegroundService(intent);
                } catch (RuntimeException ignored) {
                    // Android 12+ может запретить старт из фона — не роняем приложение.
                }
            } else {
                context.startService(intent);
            }
        } else if (running) {
            try {
                context.startService(intent);
            } catch (RuntimeException ignored) {
                // Служба уже остановлена системой.
            }
        }
    }

    public static void stop(Context context) {
        context.stopService(new Intent(context, PlaybackService.class));
    }

    @Override
    public void onCreate() {
        super.onCreate();
        running = true;
        if (Build.VERSION.SDK_INT >= 26) {
            createChannel();
        }

        session = new MediaSession(this, "MyMusic");
        session.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS
                | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
        session.setCallback(new MediaSession.Callback() {
            @Override
            public void onPlay() {
                MainActivity.command("play", 0);
            }

            @Override
            public void onPause() {
                MainActivity.command("pause", 0);
            }

            @Override
            public void onSkipToNext() {
                MainActivity.command("next", 0);
            }

            @Override
            public void onSkipToPrevious() {
                MainActivity.command("prev", 0);
            }

            @Override
            public void onSeekTo(long pos) {
                MainActivity.command("seek", pos / 1000.0);
            }

            @Override
            public void onStop() {
                MainActivity.command("pause", 0);
            }
        });
        session.setActive(true);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null) {
            String action = intent.getAction();
            if (ACTION_TOGGLE.equals(action)) {
                MainActivity.command("toggle", 0);
            } else if (ACTION_NEXT.equals(action)) {
                MainActivity.command("next", 0);
            } else if (ACTION_PREV.equals(action)) {
                MainActivity.command("prev", 0);
            } else if (ACTION_LIKE.equals(action)) {
                MainActivity.command("like", 0);
            } else if (ACTION_UPDATE.equals(action)) {
                applyState(intent);
                String signature = signature();
                // Полную пересборку уведомления (4 иконки, 4 PendingIntent)
                // делаем только когда реально изменились метаданные/статус.
                // Позиция трека обновляется редко, систему устраивает
                // экстраполяция из PlaybackState.
                if (!foregroundStarted || !signature.equals(lastSignature)) {
                    lastSignature = signature;
                    updateSession();
                    startForeground(NOTIFICATION_ID, buildNotification());
                    foregroundStarted = true;
                    lastPositionSync = SystemClock.elapsedRealtime();
                } else {
                    long now = SystemClock.elapsedRealtime();
                    if (now - lastPositionSync > 5000) {
                        lastPositionSync = now;
                        updatePlaybackState();
                    }
                }
            }
        }

        // Если система перезапустит службу без данных, показывать нечего.
        if (!hasState) {
            stopSelf();
            return START_NOT_STICKY;
        }
        return START_NOT_STICKY;
    }

    private void applyState(Intent intent) {
        playing = intent.getBooleanExtra("playing", false);
        hasTrack = intent.getBooleanExtra("hasTrack", false);
        liked = intent.getBooleanExtra("liked", false);
        title = intent.getStringExtra("title");
        artist = intent.getStringExtra("artist");
        coverUrl = intent.getStringExtra("cover");
        durationMs = intent.getLongExtra("duration", 0);
        positionMs = intent.getLongExtra("position", 0);
        if (title == null) title = "";
        if (artist == null) artist = "";
        if (coverUrl == null) coverUrl = "";

        if (!coverUrl.equals(artworkUrl)) {
            artwork = null;
            artworkUrl = coverUrl;
            loadArtwork(coverUrl);
        }
        updateLocks();
    }

    /**
     * Пока играет музыка, не даём системе усыпить процесс и отключить Wi-Fi.
     * Без этого WebView с аудио замирает через пару треков после гашения экрана.
     */
    private void updateLocks() {
        if (playing) {
            acquireLocks();
        } else {
            releaseLocks();
        }
    }

    private void acquireLocks() {
        try {
            if (wakeLock == null) {
                PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (power != null) {
                    wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                            "MyMusic:playback");
                    wakeLock.setReferenceCounted(false);
                }
            }
            if (wakeLock != null && !wakeLock.isHeld()) {
                wakeLock.acquire();
            }
        } catch (RuntimeException ignored) {
            // Некоторые прошивки запрещают wake lock без исключения — играем как раньше.
        }
        try {
            if (wifiLock == null) {
                WifiManager wifi = (WifiManager) getApplicationContext()
                        .getSystemService(Context.WIFI_SERVICE);
                if (wifi != null) {
                    wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF,
                            "MyMusic:stream");
                    wifiLock.setReferenceCounted(false);
                }
            }
            if (wifiLock != null && !wifiLock.isHeld()) {
                wifiLock.acquire();
            }
        } catch (RuntimeException ignored) {
            // Мобильный интернет тоже подходит — просто не держим Wi-Fi.
        }
    }

    private void releaseLocks() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
        } catch (RuntimeException ignored) {
            // ignore
        }
        try {
            if (wifiLock != null && wifiLock.isHeld()) {
                wifiLock.release();
            }
        } catch (RuntimeException ignored) {
            // ignore
        }
        wakeLock = null;
        wifiLock = null;
    }

    private void updateSession() {
        updatePlaybackState();

        MediaMetadata.Builder metadata = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE,
                        title.isEmpty() ? getString(R.string.app_name) : title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, artist)
                .putLong(MediaMetadata.METADATA_KEY_DURATION, durationMs);
        if (artwork != null) {
            metadata.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, artwork);
        }
        session.setMetadata(metadata.build());
        hasState = true;
    }

    /** Дешёвое обновление позиции: без пересборки метаданных и уведомления. */
    private void updatePlaybackState() {
        if (session == null) {
            return;
        }
        long actions = PlaybackState.ACTION_PLAY
                | PlaybackState.ACTION_PAUSE
                | PlaybackState.ACTION_PLAY_PAUSE
                | PlaybackState.ACTION_SKIP_TO_NEXT
                | PlaybackState.ACTION_SKIP_TO_PREVIOUS
                | PlaybackState.ACTION_SEEK_TO;
        session.setPlaybackState(new PlaybackState.Builder()
                .setActions(actions)
                .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                        positionMs, playing ? 1f : 0f)
                .build());
    }

    /**
     * Что именно рисуется в уведомлении. Позиция сюда не входит: она меняется
     * каждую секунду, а пересобирать из-за неё уведомление слишком дорого.
     */
    private String signature() {
        return (playing ? "1" : "0")
                + (hasTrack ? "1" : "0")
                + (liked ? "1" : "0")
                + '|' + title
                + '|' + artist
                + '|' + coverUrl
                + '|' + durationMs;
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent contentIntent = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        session.setSessionActivity(contentIntent);

        PendingIntent prev = PendingIntent.getService(this, 1,
                new Intent(this, PlaybackService.class).setAction(ACTION_PREV),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        PendingIntent toggle = PendingIntent.getService(this, 2,
                new Intent(this, PlaybackService.class).setAction(ACTION_TOGGLE),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        PendingIntent next = PendingIntent.getService(this, 3,
                new Intent(this, PlaybackService.class).setAction(ACTION_NEXT),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        PendingIntent like = PendingIntent.getService(this, 4,
                new Intent(this, PlaybackService.class).setAction(ACTION_LIKE),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Icon prevIcon = Icon.createWithResource(this, R.drawable.ic_prev);
        Icon toggleIcon = Icon.createWithResource(this,
                playing ? R.drawable.ic_pause : R.drawable.ic_play);
        Icon nextIcon = Icon.createWithResource(this, R.drawable.ic_next);
        Icon likeIcon = Icon.createWithResource(this,
                liked ? R.drawable.ic_favorite : R.drawable.ic_favorite_border);

        String text = artist.isEmpty() ? getString(R.string.notification_idle) : artist;
        if (!hasTrack) {
            text = getString(R.string.notification_idle);
        }

        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        builder.setSmallIcon(R.drawable.ic_stat_note)
                .setContentTitle(title.isEmpty() ? getString(R.string.app_name) : title)
                .setContentText(text)
                .setContentIntent(contentIntent)
                .setColor(0xFFFFD54A)
                .setCategory(Notification.CATEGORY_TRANSPORT)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setShowWhen(false)
                .setOnlyAlertOnce(true)
                .setOngoing(playing)
                .addAction(new Notification.Action.Builder(prevIcon,
                        getString(R.string.action_prev), prev).build())
                .addAction(new Notification.Action.Builder(toggleIcon,
                        getString(playing ? R.string.action_pause : R.string.action_play), toggle).build())
                .addAction(new Notification.Action.Builder(nextIcon,
                        getString(R.string.action_next), next).build())
                .addAction(new Notification.Action.Builder(likeIcon,
                        getString(liked ? R.string.action_remove_favorite
                                : R.string.action_add_favorite), like).build())
                .setStyle(new Notification.MediaStyle()
                        .setMediaSession(session.getSessionToken())
                        .setShowActionsInCompactView(0, 1, 2));

        if (artwork != null) {
            builder.setLargeIcon(artwork);
        }
        return builder.build();
    }

    private void loadArtwork(String url) {
        if (url.isEmpty()) {
            return;
        }
        final String expected = url;
        new Thread(() -> {
            final Bitmap bitmap = downloadBitmap(expected);
            if (bitmap == null) {
                return;
            }
            mainHandler.post(() -> {
                if (!running || !expected.equals(artworkUrl)) {
                    return;
                }
                artwork = bitmap;
                updateSession();
                NotificationManager manager =
                        (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                if (manager != null) {
                    manager.notify(NOTIFICATION_ID, buildNotification());
                }
            });
        }, "mymusic-artwork").start();
    }

    private Bitmap downloadBitmap(String address) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(address).openConnection();
            connection.setConnectTimeout(5000);
            connection.setReadTimeout(8000);
            connection.setInstanceFollowRedirects(true);
            try {
                String cookie = CookieManager.getInstance().getCookie(address);
                if (cookie != null && !cookie.isEmpty()) {
                    connection.setRequestProperty("Cookie", cookie);
                }
            } catch (RuntimeException ignored) {
                // CookieManager ещё не инициализирован — обложка не критична.
            }
            int code = connection.getResponseCode();
            if (code < 200 || code >= 300) {
                return null;
            }
            byte[] data = readAll(connection.getInputStream(), 8 * 1024 * 1024);
            if (data == null) {
                return null;
            }
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, bounds);
            int max = Math.max(bounds.outWidth, bounds.outHeight);
            int sample = 1;
            while (max / sample > 512) {
                sample *= 2;
            }
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = sample;
            return BitmapFactory.decodeByteArray(data, 0, data.length, options);
        } catch (Exception error) {
            return null;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static byte[] readAll(InputStream input, int limit) throws Exception {
        try (InputStream stream = input) {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[16 * 1024];
            int total = 0;
            int read;
            while ((read = stream.read(buffer)) != -1) {
                total += read;
                if (total > limit) {
                    return null;
                }
                output.write(buffer, 0, read);
            }
            return output.toByteArray();
        }
    }

    private void createChannel() {
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID,
                getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW);
        channel.setDescription(getString(R.string.channel_description));
        channel.setShowBadge(false);
        channel.setSound(null, null);
        channel.enableVibration(false);
        channel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        manager.createNotificationChannel(channel);
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        playing = false;
        stopSelf();
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        running = false;
        foregroundStarted = false;
        releaseLocks();
        if (session != null) {
            session.setActive(false);
            session.release();
            session = null;
        }
        stopForeground(true);
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
