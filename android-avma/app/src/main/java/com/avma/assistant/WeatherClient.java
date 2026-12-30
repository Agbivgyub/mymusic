package com.avma.assistant;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** Запросы к бесплатному API Open-Meteo (без ключа). */
public final class WeatherClient {

    public static final class Current {
        public final double temperature;
        public final double wind;
        public final int code;

        Current(double temperature, double wind, int code) {
            this.temperature = temperature;
            this.wind = wind;
            this.code = code;
        }
    }

    private WeatherClient() {
    }

    public static double[] geocode(String city) throws Exception {
        String encoded = URLEncoder.encode(city, "UTF-8");
        String address = "https://geocoding-api.open-meteo.com/v1/search?name="
                + encoded + "&count=1&language=ru&format=json";
        JSONObject root = new JSONObject(get(address));
        JSONArray results = root.optJSONArray("results");
        if (results == null || results.length() == 0) {
            throw new Exception("Город не найден: " + city);
        }
        JSONObject first = results.getJSONObject(0);
        double latitude = first.optDouble("latitude", Double.NaN);
        double longitude = first.optDouble("longitude", Double.NaN);
        if (Double.isNaN(latitude) || Double.isNaN(longitude)) {
            throw new Exception("У города нет координат");
        }
        return new double[]{latitude, longitude};
    }

    public static Current current(double latitude, double longitude) throws Exception {
        String address = "https://api.open-meteo.com/v1/forecast"
                + "?latitude=" + latitude
                + "&longitude=" + longitude
                + "&current=temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code"
                + "&timezone=auto";
        JSONObject root = new JSONObject(get(address));
        JSONObject current = root.optJSONObject("current");
        if (current == null) {
            throw new Exception("Погодный сервер вернул пустой ответ");
        }
        double temperature = current.optDouble("temperature_2m", Double.NaN);
        double wind = current.optDouble("wind_speed_10m", Double.NaN);
        int code = current.optInt("weather_code", -1);
        if (Double.isNaN(temperature) || code < 0) {
            throw new Exception("В ответе нет температуры");
        }
        return new Current(temperature, wind, code);
    }

    public static String describe(int code) {
        if (code == 0) return "ясно";
        if (code == 1) return "преимущественно ясно";
        if (code == 2) return "переменная облачность";
        if (code == 3) return "пасмурно";
        if (code == 45 || code == 48) return "туман";
        if (code >= 51 && code <= 57) return "морось";
        if (code >= 61 && code <= 67) return "дождь";
        if (code >= 71 && code <= 77) return "снег";
        if (code >= 80 && code <= 82) return "ливень";
        if (code == 85 || code == 86) return "снегопад";
        if (code >= 95) return "гроза";
        return "облачно";
    }

    public static String temperature(double value) {
        long rounded = Math.round(value);
        String word = "градусов";
        long lastTwo = Math.abs(rounded) % 100;
        long last = Math.abs(rounded) % 10;
        if (lastTwo >= 11 && lastTwo <= 14) {
            word = "градусов";
        } else if (last == 1) {
            word = "градус";
        } else if (last >= 2 && last <= 4) {
            word = "градуса";
        }
        if (rounded > 0) {
            return String.valueOf(rounded) + " " + word + " тепла";
        }
        if (rounded < 0) {
            return Math.abs(rounded) + " " + word + " мороза";
        }
        return "ноль градусов";
    }

    public static String wind(double value) {
        if (Double.isNaN(value) || value < 0) return "";
        return ". Ветер " + String.format(Locale.getDefault(), "%.1f", value) + " метров в секунду";
    }

    private static String get(String address) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        connection.setConnectTimeout(10000);
        connection.setReadTimeout(10000);
        connection.setRequestMethod("GET");
        connection.setRequestProperty("Accept", "application/json");
        InputStream stream = null;
        BufferedReader reader = null;
        try {
            int code = connection.getResponseCode();
            if (code != HttpURLConnection.HTTP_OK) {
                throw new Exception("Погодный сервер ответил HTTP " + code);
            }
            stream = connection.getInputStream();
            reader = new BufferedReader(new InputStreamReader(stream, StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) {
                result.append(line);
            }
            return result.toString();
        } finally {
            if (reader != null) {
                try { reader.close(); } catch (Exception ignored) { }
            } else if (stream != null) {
                try { stream.close(); } catch (Exception ignored) { }
            }
            connection.disconnect();
        }
    }
}
