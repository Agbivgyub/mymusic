package com.avma.assistant;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.Base64;
import android.util.Log;

import com.k2fsa.sherpa.onnx.EndpointConfig;
import com.k2fsa.sherpa.onnx.EndpointRule;
import com.k2fsa.sherpa.onnx.FeatureConfig;
import com.k2fsa.sherpa.onnx.OnlineLMConfig;
import com.k2fsa.sherpa.onnx.OnlineModelConfig;
import com.k2fsa.sherpa.onnx.OnlineRecognizer;
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig;
import com.k2fsa.sherpa.onnx.OnlineRecognizerResult;
import com.k2fsa.sherpa.onnx.OnlineStream;
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * AVMA: слушает микрофон, распознаёт речь и отвечает голосом.
 * Распознавание: сначала пробуем ПК (sherpa-onnx websocket), если ПК доступен и пинг нормальный;
 * иначе используем встроенный sherpa-onnx на телефоне.
 */
public class AvmaService extends Service implements TextToSpeech.OnInitListener {

    public static final String ACTION_STATUS = "com.avma.assistant.STATUS";
    public static final String EXTRA_STATUS = "status";
    public static final String ACTION_SAY = "com.avma.assistant.SAY";
    public static final String EXTRA_COMMAND = "command";
    public static final String ACTION_STOP = "com.avma.assistant.STOP";

    public static volatile boolean isRunning = false;

    private static final String TAG = "AVMA";
    private static final String CHANNEL_ID = "avma_listening";
    private static final int NOTIFICATION_ID = 1;
    private static final String WAKE_WORD = "авма";
    private static final String UTTERANCE_ID = "avma_reply";
    private static final int SAMPLE_RATE = 16000;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final AtomicBoolean workerRunning = new AtomicBoolean(false);
    private Thread workerThread;
    private TextToSpeech tts;
    private boolean ttsReady;
    private boolean speaking;
    private boolean awaitingCommand;
    private boolean stopAfterSpeak;
    private LocationManager locationManager;

    // Built-in recognizer (lazy)
    private OnlineRecognizer localRecognizer;
    private String localModelDir;

    @Override
    public void onCreate() {
        super.onCreate();
        locationManager = (LocationManager) getSystemService(Context.LOCATION_SERVICE);
        tts = new TextToSpeech(this, this);
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String utteranceId) { }
            @Override public void onDone(String utteranceId) { speechFinished(); }
            @Override public void onError(String utteranceId) { speechFinished(); }
        });
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? "" : intent.getAction();
        if (ACTION_STOP.equals(action)) { stopSelf(); return START_NOT_STICKY; }

        isRunning = true;
        startForegroundNotification();

        if (ACTION_SAY.equals(action)) {
            String command = intent.getStringExtra(EXTRA_COMMAND);
            if (command != null && !command.trim().isEmpty()) {
                awaitingCommand = false;
                handleCommand(normalize(command), true);
            }
            return START_STICKY;
        }

        if (!hasRecordPermission()) {
            broadcast("Дайте AVMA разрешение на микрофон, затем нажмите «Включить».");
            return START_STICKY;
        }
        ensureWorker();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        isRunning = false;
        workerRunning.set(false);
        Thread t = workerThread;
        workerThread = null;
        if (t != null) t.interrupt();
        if (tts != null) { tts.shutdown(); tts = null; }
        if (localRecognizer != null) {
            try { localRecognizer.release(); } catch (Throwable ignored) { }
            localRecognizer = null;
        }
        broadcast("AVMA выключена.");
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override
    public void onInit(int status) {
        if (status != TextToSpeech.SUCCESS || tts == null) {
            ttsReady = false;
            broadcast("Не удалось включить синтез речи. Проверьте голосовые данные Android.");
            return;
        }
        int language = tts.setLanguage(new Locale("ru"));
        ttsReady = language != TextToSpeech.LANG_MISSING_DATA && language != TextToSpeech.LANG_NOT_SUPPORTED;
        if (!ttsReady) {
            broadcast("В Android не найден русский голос. Установите его в настройках TTS.");
        } else {
            ensureWorker();
        }
    }

    // --- worker loop ---------------------------------------------------

    private synchronized void ensureWorker() {
        if (!isRunning || !ttsReady || !hasRecordPermission()) return;
        if (workerThread != null && workerThread.isAlive()) return;
        workerRunning.set(true);
        workerThread = new Thread(new Runnable() {
            @Override public void run() { workerLoop(); }
        }, "avma-listen");
        workerThread.start();
    }

    private void workerLoop() {
        while (isRunning && workerRunning.get()) {
            if (speaking) { sleepQuiet(200); continue; }
            String host = AvmaPreferences.getPcHost(this);
            int port = AvmaPreferences.getPcPort(this);
            boolean usedPc = false;
            if (host != null && !host.isEmpty()) {
                if (isPcReachable(host, port)) {
                    broadcast("ПК доступен (" + host + ":" + port + "). Подключаю распознавание на ПК…");
                    try {
                        usedPc = listenViaPcWebSocket(host, port);
                    } catch (Throwable e) {
                        Log.w(TAG, "PC STT failed: " + e.getMessage());
                        broadcast("ПК-распознавание недоступно: " + safeMsg(e) + ". Переключаюсь на встроенное.");
                    }
                } else {
                    broadcast("ПК " + host + ":" + port + " не отвечает. Использую встроенное распознавание.");
                }
            }
            if (!isRunning || !workerRunning.get()) break;
            if (speaking) continue;
            // Built-in fallback
            try {
                listenViaLocalSherpa();
            } catch (Throwable e) {
                Log.e(TAG, "Local STT failed: " + e.getMessage(), e);
                broadcast("Ошибка встроенного распознавания: " + safeMsg(e));
                sleepQuiet(1500);
            }
            // If PC was attempted and failed, loop will retry PC check; small backoff.
            if (!usedPc) sleepQuiet(300);
        }
    }

    private boolean isPcReachable(String host, int port) {
        Socket s = null;
        try {
            s = new Socket();
            s.connect(new InetSocketAddress(host, port), 1200);
            return true;
        } catch (Throwable e) {
            return false;
        } finally {
            try { if (s != null) s.close(); } catch (Throwable ignored) { }
        }
    }

    // --- PC websocket mode (sherpa-onnx-online-websocket-server) ------

    private boolean listenViaPcWebSocket(String host, int port) throws Exception {
        Socket socket = new Socket();
        socket.connect(new InetSocketAddress(host, port), 2000);
        socket.setSoTimeout(8000);
        BufferedInputStream in = new BufferedInputStream(socket.getInputStream());
        BufferedOutputStream out = new BufferedOutputStream(socket.getOutputStream());
        try {
            wsHandshake(in, out, host, port);
            broadcast(awaitingCommand ? "Слушаю команду (ПК)…" : "Слушаю (ПК). Скажите «АВМА».");
            AudioRecord record = createAudioRecord();
            if (record == null) throw new IOException("Не удалось открыть микрофон");
            byte[] pcm = new byte[3200]; // 0.1s at 16kHz 16bit mono
            float[] samples = new float[1600];
            boolean gotFinal = false;
            long started = System.currentTimeMillis();
            long lastVoice = started;
            try {
                record.startRecording();
                while (isRunning && workerRunning.get() && !speaking) {
                    int n = record.read(pcm, 0, pcm.length);
                    if (n <= 0) continue;
                    int count = n / 2;
                    for (int i = 0; i < count; i++) {
                        short s = (short) ((pcm[i * 2] & 0xff) | (pcm[i * 2 + 1] << 8));
                        samples[i] = s / 32768.0f;
                    }
                    // send as binary float32 little-endian
                    byte[] payload = floatsToBytes(samples, count);
                    wsSend(out, payload, 2); // binary
                    out.flush();

                    // read available server messages (non-fatal timeout)
                    String msg = wsReadTextIfAvailable(in);
                    while (msg != null) {
                        String text = extractJsonText(msg);
                        if (text != null && !text.trim().isEmpty()) {
                            lastVoice = System.currentTimeMillis();
                            String norm = normalize(text);
                            broadcast("ПК: " + text);
                            if (handleRecognizedText(norm, text)) { gotFinal = true; break; }
                        }
                        // server signals segment end via segment field; treat as final
                        if (isJsonFinal(msg) && !gotFinal) {
                            // if there was text it was handled above
                        }
                        msg = wsReadTextIfAvailable(in);
                    }
                    if (gotFinal) break;
                    long now = System.currentTimeMillis();
                    if (!awaitingCommand && (now - started) > 12000 && (now - lastVoice) > 4000) break; // idle cycle
                    if (awaitingCommand && (now - started) > 10000 && (now - lastVoice) > 3500) break;
                }
                // send tail padding + EOF
                try {
                    byte[] tail = floatsToBytes(new float[4800], 4800); // 0.3s silence
                    wsSend(out, tail, 2); out.flush();
                    wsSendText(out, "{\"eof\":1}"); out.flush();
                    // read remaining messages briefly
                    long endWait = System.currentTimeMillis() + 1500;
                    while (System.currentTimeMillis() < endWait && !gotFinal) {
                        String msg = wsReadTextIfAvailable(in);
                        if (msg == null) { sleepQuiet(50); continue; }
                        String text = extractJsonText(msg);
                        if (text != null && !text.trim().isEmpty()) {
                            String norm = normalize(text);
                            broadcast("ПК: " + text);
                            if (handleRecognizedText(norm, text)) { gotFinal = true; break; }
                        }
                    }
                } catch (Throwable ignored) { }
            } finally {
                try { record.stop(); } catch (Throwable ignored) { }
                try { record.release(); } catch (Throwable ignored) { }
            }
            return true; // PC session ran (even if no command)
        } finally {
            try { wsClose(out); } catch (Throwable ignored) { }
            try { socket.close(); } catch (Throwable ignored) { }
        }
    }

    private void wsHandshake(BufferedInputStream in, BufferedOutputStream out, String host, int port) throws IOException {
        String key = Base64.encodeToString(randomBytes(16), Base64.NO_WRAP);
        String req = "GET / HTTP/1.1\r\n" +
                "Host: " + host + ":" + port + "\r\n" +
                "Upgrade: websocket\r\n" +
                "Connection: Upgrade\r\n" +
                "Sec-WebSocket-Key: " + key + "\r\n" +
                "Sec-WebSocket-Version: 13\r\n\r\n";
        out.write(req.getBytes("UTF-8"));
        out.flush();
        StringBuilder sb = new StringBuilder();
        int state = 0;
        while (sb.length() < 8192) {
            int b = in.read();
            if (b < 0) throw new IOException("WS handshake closed");
            sb.append((char) b);
            int len = sb.length();
            if (len >= 4) {
                char c1 = sb.charAt(len - 4), c2 = sb.charAt(len - 3), c3 = sb.charAt(len - 2), c4 = sb.charAt(len - 1);
                if (c1 == '\r' && c2 == '\n' && c3 == '\r' && c4 == '\n') break;
            }
        }
        String resp = sb.toString().toLowerCase(Locale.US);
        if (!resp.contains(" 101 ")) throw new IOException("WS handshake failed: " + firstLine(sb.toString()));
    }

    private String firstLine(String s) {
        int i = s.indexOf('\r');
        if (i < 0) i = s.indexOf('\n');
        return i > 0 ? s.substring(0, i) : s;
    }

    private void wsSend(BufferedOutputStream out, byte[] payload, int opcode) throws IOException {
        out.write(0x80 | (opcode & 0x0f)); // FIN + opcode
        int len = payload.length;
        if (len < 126) {
            out.write(0x80 | len); // masked
        } else if (len < 65536) {
            out.write(0x80 | 126);
            out.write((len >> 8) & 0xff);
            out.write(len & 0xff);
        } else {
            out.write(0x80 | 127);
            for (int i = 7; i >= 0; i--) out.write((int) ((len >> (8 * i)) & 0xff));
        }
        byte[] mask = randomBytes(4);
        out.write(mask);
        for (int i = 0; i < payload.length; i++) {
            out.write((payload[i] ^ mask[i % 4]) & 0xff);
        }
    }

    private void wsSendText(BufferedOutputStream out, String text) throws IOException {
        wsSend(out, text.getBytes("UTF-8"), 1);
    }

    private void wsClose(BufferedOutputStream out) throws IOException {
        try { wsSend(out, new byte[0], 8); out.flush(); } catch (Throwable ignored) { }
    }

    private String wsReadTextIfAvailable(BufferedInputStream in) throws IOException {
        if (in.available() <= 0) return null;
        int b1 = in.read();
        if (b1 < 0) return null;
        int b2 = in.read();
        if (b2 < 0) return null;
        int opcode = b1 & 0x0f;
        boolean masked = (b2 & 0x80) != 0;
        long len = (b2 & 0x7f);
        if (len == 126) {
            int hi = in.read(), lo = in.read();
            if (lo < 0) return null;
            len = ((hi & 0xff) << 8) | (lo & 0xff);
        } else if (len == 127) {
            len = 0;
            for (int i = 0; i < 8; i++) { int v = in.read(); if (v < 0) return null; len = (len << 8) | (v & 0xff); }
        }
        byte[] mask = new byte[4];
        if (masked) readFully(in, mask, 0, 4);
        byte[] data = new byte[(int) Math.min(len, 1024 * 64)];
        readFully(in, data, 0, data.length);
        if (masked) {
            for (int i = 0; i < data.length; i++) data[i] = (byte) (data[i] ^ mask[i % 4]);
        }
        if (opcode == 8) return null; // close
        if (opcode == 9) { /* ping - ignore */ return null; }
        if (opcode == 1) return new String(data, "UTF-8");
        return null;
    }

    private void readFully(InputStream in, byte[] buf, int off, int len) throws IOException {
        int got = 0;
        while (got < len) {
            int n = in.read(buf, off + got, len - got);
            if (n < 0) throw new IOException("Unexpected EOF");
            got += n;
        }
    }

    private byte[] randomBytes(int n) {
        byte[] b = new byte[n];
        new SecureRandom().nextBytes(b);
        return b;
    }

    private byte[] floatsToBytes(float[] samples, int count) {
        ByteBuffer bb = ByteBuffer.allocate(count * 4).order(ByteOrder.LITTLE_ENDIAN);
        for (int i = 0; i < count; i++) bb.putFloat(samples[i]);
        return bb.array();
    }

    private String extractJsonText(String json) {
        if (json == null) return null;
        // very small JSON pick: "text":"..."
        String key = "\"text\"";
        int i = json.indexOf(key);
        if (i < 0) return null;
        int colon = json.indexOf(':', i + key.length());
        if (colon < 0) return null;
        int q = json.indexOf('"', colon + 1);
        if (q < 0) return null;
        StringBuilder out = new StringBuilder();
        boolean esc = false;
        for (int p = q + 1; p < json.length(); p++) {
            char c = json.charAt(p);
            if (esc) { out.append(c); esc = false; continue; }
            if (c == '\\') { esc = true; continue; }
            if (c == '"') break;
            out.append(c);
        }
        String text = out.toString().trim();
        return text.isEmpty() ? null : text;
    }

    private boolean isJsonFinal(String json) {
        if (json == null) return false;
        return json.contains("\"segment\"") || json.contains("\"final\":true") || json.contains("\"is_final\":true");
    }

    // --- Built-in sherpa-onnx mode ------------------------------------

    private void listenViaLocalSherpa() throws Exception {
        OnlineRecognizer recognizer = getOrCreateLocalRecognizer();
        if (recognizer == null) throw new IOException("Встроенная модель распознавания не найдена");

        AudioRecord record = createAudioRecord();
        if (record == null) throw new IOException("Не удалось открыть микрофон");

        OnlineStream stream = recognizer.createStream("");
        broadcast(awaitingCommand ? "Слушаю команду (встроенный)…" : "Слушаю (встроенный). Скажите «АВМА».");
        byte[] pcm = new byte[3200];
        float[] samples = new float[1600];
        String lastText = "";
        long started = System.currentTimeMillis();
        long lastVoice = started;
        boolean handled = false;
        try {
            record.startRecording();
            while (isRunning && workerRunning.get() && !speaking) {
                int n = record.read(pcm, 0, pcm.length);
                if (n <= 0) continue;
                int count = n / 2;
                for (int i = 0; i < count; i++) {
                    short s = (short) ((pcm[i * 2] & 0xff) | (pcm[i * 2 + 1] << 8));
                    samples[i] = s / 32768.0f;
                }
                stream.acceptWaveform(samples, SAMPLE_RATE);
                while (recognizer.isReady(stream)) {
                    recognizer.decode(stream);
                }
                OnlineRecognizerResult result = recognizer.getResult(stream);
                String text = result == null ? "" : safeText(result.getText());
                if (!text.isEmpty() && !text.equals(lastText)) {
                    lastText = text;
                    lastVoice = System.currentTimeMillis();
                    String norm = normalize(text);
                    broadcast("Слышу: " + text);
                    // quick wake/command detection
                    if (handleRecognizedText(norm, text)) { handled = true; break; }
                }
                if (recognizer.isEndpoint(stream)) {
                    if (!lastText.trim().isEmpty()) {
                        // final segment
                        String norm = normalize(lastText);
                        if (handleRecognizedText(norm, lastText)) { handled = true; break; }
                    }
                    recognizer.reset(stream);
                    lastText = "";
                }
                long now = System.currentTimeMillis();
                if (!awaitingCommand && (now - started) > 15000 && (now - lastVoice) > 5000) break;
                if (awaitingCommand && (now - started) > 12000 && (now - lastVoice) > 4000) break;
            }
        } finally {
            try { record.stop(); } catch (Throwable ignored) { }
            try { record.release(); } catch (Throwable ignored) { }
            try { stream.release(); } catch (Throwable ignored) { }
        }
        if (!handled && awaitingCommand && !lastText.trim().isEmpty()) {
            handleRecognizedText(normalize(lastText), lastText);
        }
    }

    private synchronized OnlineRecognizer getOrCreateLocalRecognizer() throws Exception {
        if (localRecognizer != null) return localRecognizer;
        File dir = ensureModelCopied();
        if (dir == null) return null;
        localModelDir = dir.getAbsolutePath();

        OnlineTransducerModelConfig transducer = new OnlineTransducerModelConfig();
        transducer.setEncoder(new File(dir, "encoder.int8.onnx").getAbsolutePath());
        transducer.setDecoder(new File(dir, "decoder.onnx").getAbsolutePath());
        transducer.setJoiner(new File(dir, "joiner.int8.onnx").getAbsolutePath());

        OnlineModelConfig modelConfig = new OnlineModelConfig();
        modelConfig.setTransducer(transducer);
        modelConfig.setTokens(new File(dir, "tokens.txt").getAbsolutePath());
        modelConfig.setNumThreads(1);
        modelConfig.setDebug(false);
        modelConfig.setProvider("cpu");

        FeatureConfig featConfig = new FeatureConfig();
        featConfig.setSampleRate(SAMPLE_RATE);
        featConfig.setFeatureDim(80);

        EndpointRule rule1 = new EndpointRule(false, 2.4f, 0.0f);
        EndpointRule rule2 = new EndpointRule(true, 0.8f, 0.0f);
        EndpointRule rule3 = new EndpointRule(false, 0.0f, 20.0f);
        EndpointConfig endpointConfig = new EndpointConfig(rule1, rule2, rule3);

        OnlineRecognizerConfig config = new OnlineRecognizerConfig();
        config.setFeatConfig(featConfig);
        config.setModelConfig(modelConfig);
        config.setEndpointConfig(endpointConfig);
        config.setEnableEndpoint(true);
        config.setDecodingMethod("greedy_search");
        config.setMaxActivePaths(4);

        localRecognizer = new OnlineRecognizer(null, config);
        broadcast("Встроенная модель загружена.");
        return localRecognizer;
    }

    private File ensureModelCopied() throws IOException {
        File outDir = new File(getFilesDir(), "sherpa-ru");
        if (!outDir.exists() && !outDir.mkdirs()) throw new IOException("Не удалось создать каталог модели");
        String[] files = new String[]{"encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt"};
        for (String name : files) {
            File out = new File(outDir, name);
            if (out.exists() && out.length() > 0) continue;
            copyAsset("sherpa-ru/" + name, out);
        }
        return outDir;
    }

    private void copyAsset(String assetName, File out) throws IOException {
        InputStream in = null;
        OutputStream os = null;
        try {
            in = getAssets().open(assetName);
            os = new FileOutputStream(out);
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) >= 0) os.write(buf, 0, n);
            os.flush();
        } finally {
            try { if (in != null) in.close(); } catch (Throwable ignored) { }
            try { if (os != null) os.close(); } catch (Throwable ignored) { }
        }
    }

    private AudioRecord createAudioRecord() {
        int minBuf = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        int bufSize = Math.max(minBuf, SAMPLE_RATE / 5 * 2);
        try {
            AudioRecord record = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, bufSize);
            if (record.getState() != AudioRecord.STATE_INITIALIZED) {
                try { record.release(); } catch (Throwable ignored) { }
                return null;
            }
            return record;
        } catch (Throwable e) {
            Log.e(TAG, "AudioRecord: " + e.getMessage());
            return null;
        }
    }

    // --- command handling ---------------------------------------------

    /** @return true if command was consumed (wake+command or command in awaiting mode). */
    private boolean handleRecognizedText(String normalized, String original) {
        if (normalized == null || normalized.isEmpty()) return false;
        boolean wake = containsWake(normalized);
        if (wake) {
            awaitingCommand = true;
            String command = stripWake(normalized);
            if (command.isEmpty()) {
                speak("Да, я слушаю.");
                return true;
            }
            awaitingCommand = false;
            handleCommand(command, false);
            return true;
        }
        if (awaitingCommand) {
            awaitingCommand = false;
            handleCommand(normalized, false);
            return true;
        }
        return false;
    }

    private void handleCommand(String command, boolean fromText) {
        String text = normalize(command);
        if (text.isEmpty()) return;
        broadcast("Команда: " + command);

        if (text.contains("выключ") || text.contains("останови") || text.contains("стоп")) {
            stopAfterSpeak = true;
            speak("Выключаюсь. До встречи.");
            return;
        }
        if (text.contains("как тебя зовут") || text.contains("твое имя") || text.contains("твоё имя")) {
            speak("Меня зовут AVMA.");
            return;
        }
        if (text.contains("привет") || text.contains("здравств")) {
            speak("Привет! Я AVMA. Умею говорить время и погоду.");
            return;
        }
        if (text.contains("сколько времени") || text.contains("который час")
                || text.equals("время") || text.contains("время")) {
            speakTime();
            return;
        }
        if (text.contains("погод")) {
            speakWeather(text, fromText);
            return;
        }
        speak("Пока я умею говорить время и погоду. Скажите: погода или время.");
    }

    private void speakTime() {
        SimpleDateFormat format = new SimpleDateFormat("HH:mm", Locale.getDefault());
        speak("Сейчас " + format.format(new Date()) + ".");
    }

    private void speakWeather(final String command, final boolean explicitText) {
        final String requestedCity = extractCity(command);
        broadcast(requestedCity == null ? "Узнаю погоду…" : "Узнаю погоду в городе " + requestedCity + "…");

        new Thread(new Runnable() {
            @Override
            public void run() {
                double[] coordinates = null;
                String label = "";
                boolean nearby = false;

                if (requestedCity != null && !requestedCity.isEmpty()) {
                    try {
                        coordinates = WeatherClient.geocode(requestedCity);
                        label = capitalize(requestedCity);
                    } catch (Exception error) {
                        final String msg = "Не нашла город " + requestedCity + ".";
                        mainHandler.post(new Runnable() { @Override public void run() { speak(msg); } });
                        return;
                    }
                } else if (hasLocationPermission()) {
                    Location location = lastKnownLocation();
                    if (location != null) {
                        coordinates = new double[]{location.getLatitude(), location.getLongitude()};
                        nearby = true;
                    }
                }

                if (coordinates == null) {
                    String city = AvmaPreferences.getCity(AvmaService.this);
                    try {
                        coordinates = WeatherClient.geocode(city);
                        label = city;
                    } catch (Exception error) {
                        mainHandler.post(new Runnable() { @Override public void run() { speak("Не удалось определить город. Проверьте настройки AVMA."); } });
                        return;
                    }
                }

                final String finalLabel = label;
                final boolean finalNearby = nearby;
                try {
                    final WeatherClient.Current current = WeatherClient.current(coordinates[0], coordinates[1]);
                    mainHandler.post(new Runnable() {
                        @Override
                        public void run() {
                            String where;
                            if (finalNearby) where = "рядом с вами";
                            else if (!finalLabel.isEmpty()) where = "в городе " + finalLabel;
                            else where = "";
                            String answer = "Сейчас" + (where.isEmpty() ? "" : " " + where) + " "
                                    + WeatherClient.temperature(current.temperature) + ", "
                                    + WeatherClient.describe(current.code)
                                    + WeatherClient.wind(current.wind) + ".";
                            if (explicitText) broadcast("AVMA: " + answer);
                            speak(answer);
                        }
                    });
                } catch (final Exception error) {
                    mainHandler.post(new Runnable() { @Override public void run() { speak("Не удалось узнать погоду. Проверьте интернет."); } });
                }
            }
        }, "avma-weather").start();
    }

    private String extractCity(String command) {
        String text = normalize(command);
        String[] markers = {"погода в ", "погоду в ", "погода ", "погоду ", "погоды в ", "погоды "};
        for (String marker : markers) {
            int index = text.indexOf(marker);
            if (index >= 0) {
                String rest = text.substring(index + marker.length()).trim();
                if (!rest.isEmpty()) return rest;
            }
        }
        return null;
    }

    private Location lastKnownLocation() {
        if (locationManager == null || !hasLocationPermission()) return null;
        Location result = null;
        try { result = locationManager.getLastKnownLocation(LocationManager.NETWORK_PROVIDER); } catch (SecurityException ignored) { }
        if (result == null) {
            try { result = locationManager.getLastKnownLocation(LocationManager.GPS_PROVIDER); } catch (SecurityException ignored) { }
        }
        return result;
    }

    // --- speech / TTS --------------------------------------------------

    private void speak(String text) {
        if (text == null || text.trim().isEmpty()) return;
        broadcast("AVMA: " + text);
        if (!ttsReady || tts == null) return;
        speaking = true;
        Bundle params = new Bundle();
        params.putString(TextToSpeech.Engine.KEY_PARAM_UTTERANCE_ID, UTTERANCE_ID);
        tts.speak(text, TextToSpeech.QUEUE_FLUSH, params, UTTERANCE_ID);
    }

    private void speechFinished() {
        speaking = false;
        if (stopAfterSpeak) { stopAfterSpeak = false; stopSelf(); return; }
        // worker loop will resume listening automatically
    }

    private void broadcast(String status) {
        Intent intent = new Intent(ACTION_STATUS);
        intent.putExtra(EXTRA_STATUS, status);
        sendBroadcast(intent);
    }

    // --- utils ---------------------------------------------------------

    private String normalize(String value) {
        if (value == null) return "";
        String text = value.toLowerCase(new Locale("ru")).replace('ё', 'е');
        text = text.replaceAll("[^a-zа-я0-9 ]+", " ");
        return text.replaceAll("\\s+", " ").trim();
    }

    private boolean containsWake(String normalized) {
        return normalized.contains(WAKE_WORD) || normalized.contains("а вма") || normalized.contains("avma") || normalized.contains("авм");
    }

    private String stripWake(String normalized) {
        return normalized.replace("а вма", " ").replace(WAKE_WORD, " ").replace("avma", " ").replace("авм", " ").replaceAll("\\s+", " ").trim();
    }

    private String capitalize(String value) {
        if (value == null || value.isEmpty()) return "";
        return value.substring(0, 1).toUpperCase(new Locale("ru")) + value.substring(1);
    }

    private boolean hasRecordPermission() {
        if (Build.VERSION.SDK_INT < 23) return true;
        return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasLocationPermission() {
        if (Build.VERSION.SDK_INT < 23) return true;
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private void sleepQuiet(long ms) { try { Thread.sleep(ms); } catch (InterruptedException ignored) { Thread.currentThread().interrupt(); } }

    private String safeMsg(Throwable e) { return e == null || e.getMessage() == null ? "ошибка" : e.getMessage(); }
    private String safeText(String s) { return s == null ? "" : s.trim(); }

    private void startForegroundNotification() {
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(CHANNEL_ID, "AVMA слушает", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("Прослушивание wake-word «АВМА»");
            manager.createNotificationChannel(channel);
        }
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent stop = PendingIntent.getService(this, 1, new Intent(this, AvmaService.class).setAction(ACTION_STOP), flags);
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) builder = new Notification.Builder(this, CHANNEL_ID);
        else builder = new Notification.Builder(this);
        builder.setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("AVMA")
                .setContentText("Слушаю. Скажите «АВМА, погода» или «АВМА, время».")
                .setOngoing(true)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Стоп", stop);
        Notification notification = builder.build();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }
}
