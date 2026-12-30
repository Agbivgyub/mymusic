package com.avma.assistant;

import android.Manifest;
import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;

/** Главный экран AVMA. */
public class MainActivity extends Activity {

    private static final int REQ_PERMISSIONS = 101;

    private TextView statusText;
    private Button listenButton;
    private EditText commandInput;
    private EditText cityInput;
    private EditText pcHostInput;
    private EditText pcPortInput;

    private final BroadcastReceiver statusReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            String status = intent == null ? "" : intent.getStringExtra(AvmaService.EXTRA_STATUS);
            if (status != null && !status.isEmpty()) {
                statusText.setText(status);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        statusText = (TextView) findViewById(R.id.status_text);
        listenButton = (Button) findViewById(R.id.listen_button);
        commandInput = (EditText) findViewById(R.id.command_input);
        cityInput = (EditText) findViewById(R.id.city_input);
        pcHostInput = (EditText) findViewById(R.id.pc_host_input);
        pcPortInput = (EditText) findViewById(R.id.pc_port_input);

        cityInput.setText(AvmaPreferences.getCity(this));
        pcHostInput.setText(AvmaPreferences.getPcHost(this));
        pcPortInput.setText(String.valueOf(AvmaPreferences.getPcPort(this)));

        listenButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                toggleListening();
            }
        });

        findViewById(R.id.run_command_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                String command = commandInput.getText().toString().trim();
                if (command.isEmpty()) {
                    Toast.makeText(MainActivity.this, "Введите команду: погода или время", Toast.LENGTH_SHORT).show();
                    return;
                }
                sendCommand(command);
                commandInput.setText("");
            }
        });

        findViewById(R.id.time_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                sendCommand("время");
            }
        });

        findViewById(R.id.weather_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                sendCommand("погода");
            }
        });

        findViewById(R.id.save_city_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                String city = cityInput.getText().toString().trim();
                AvmaPreferences.setCity(MainActivity.this, city);
                cityInput.setText(AvmaPreferences.getCity(MainActivity.this));
                Toast.makeText(MainActivity.this, "Город сохранён: " + AvmaPreferences.getCity(MainActivity.this),
                        Toast.LENGTH_SHORT).show();
            }
        });

        findViewById(R.id.save_pc_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                String host = pcHostInput.getText().toString().trim();
                int port = AvmaPreferences.getPcPort(MainActivity.this);
                try { port = Integer.parseInt(pcPortInput.getText().toString().trim()); } catch (Exception ignored) { }
                AvmaPreferences.setPcHost(MainActivity.this, host);
                AvmaPreferences.setPcPort(MainActivity.this, port);
                pcHostInput.setText(AvmaPreferences.getPcHost(MainActivity.this));
                pcPortInput.setText(String.valueOf(AvmaPreferences.getPcPort(MainActivity.this)));
                Toast.makeText(MainActivity.this, "Настройки ПК сохранены", Toast.LENGTH_SHORT).show();
            }
        });

        findViewById(R.id.permissions_button).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                requestNeededPermissions();
            }
        });

        statusText.setText("AVMA готова. Нажмите «Включить», затем скажите «АВМА, время».");
    }

    @Override
    protected void onResume() {
        super.onResume();
        registerReceiver(statusReceiver, new IntentFilter(AvmaService.ACTION_STATUS));
        updateButton();
    }

    @Override
    protected void onPause() {
        try { unregisterReceiver(statusReceiver); } catch (IllegalArgumentException ignored) { }
        super.onPause();
    }

    private void toggleListening() {
        if (!hasMicrophonePermission()) {
            requestNeededPermissions();
            return;
        }
        if (AvmaService.isRunning) {
            stopService(new Intent(this, AvmaService.class));
            statusText.setText("Выключаю AVMA…");
        } else {
            startServiceSafe(new Intent(this, AvmaService.class));
            statusText.setText("Включаю AVMA…");
        }
        listenButton.postDelayed(new Runnable() {
            @Override
            public void run() {
                updateButton();
            }
        }, 400);
    }

    private void sendCommand(String command) {
        Intent intent = new Intent(MainActivity.this, AvmaService.class);
        intent.setAction(AvmaService.ACTION_SAY);
        intent.putExtra(AvmaService.EXTRA_COMMAND, command);
        startServiceSafe(intent);
    }

    private void startServiceSafe(Intent intent) {
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(intent);
        } else {
            startService(intent);
        }
    }

    private void updateButton() {
        listenButton.setText(AvmaService.isRunning ? R.string.stop_listening : R.string.start_listening);
    }

    private boolean hasMicrophonePermission() {
        if (Build.VERSION.SDK_INT < 23) return true;
        return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    private void requestNeededPermissions() {
        if (Build.VERSION.SDK_INT < 23) return;
        String[] permissions;
        if (Build.VERSION.SDK_INT >= 33) {
            permissions = new String[]{
                    Manifest.permission.RECORD_AUDIO,
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION,
                    Manifest.permission.POST_NOTIFICATIONS
            };
        } else {
            permissions = new String[]{
                    Manifest.permission.RECORD_AUDIO,
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION
            };
        }
        requestPermissions(permissions, REQ_PERMISSIONS);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_PERMISSIONS) return;
        if (hasMicrophonePermission()) {
            Toast.makeText(this, "Разрешения есть. Нажмите «Включить».", Toast.LENGTH_SHORT).show();
        } else {
            Toast.makeText(this, "Без разрешения на микрофон AVMA не сможет слушать.", Toast.LENGTH_LONG).show();
        }
        updateButton();
    }
}
