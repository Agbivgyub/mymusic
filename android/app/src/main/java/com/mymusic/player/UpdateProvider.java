package com.mymusic.player;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Отдаёт скачанный APK системному установщику.
 *
 * Начиная с Android 7 нельзя передавать установщику file:// — нужен
 * content://. AndroidX FileProvider в сборке недоступен (проект собирается
 * без Gradle), поэтому здесь минимальный провайдер только для одного файла
 * в кэше приложения.
 */
public class UpdateProvider extends ContentProvider {

    public static final String AUTHORITY = "com.mymusic.player.updates";
    public static final String FILE_NAME = "MyMusic-update.apk";

    public static Uri apkUri() {
        return Uri.parse("content://" + AUTHORITY + "/" + FILE_NAME);
    }

    public static File apkFile(Context context) {
        return new File(context.getCacheDir(), FILE_NAME);
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!FILE_NAME.equals(uri.getLastPathSegment())) {
            throw new FileNotFoundException("Неизвестный файл обновления");
        }
        Context context = getContext();
        if (context == null) {
            throw new FileNotFoundException("Нет контекста");
        }
        File file = apkFile(context);
        if (!file.isFile()) {
            throw new FileNotFoundException("APK ещё не скачан");
        }
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public String getType(Uri uri) {
        return "application/vnd.android.package-archive";
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
                        String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection,
                      String[] selectionArgs) {
        return 0;
    }
}
