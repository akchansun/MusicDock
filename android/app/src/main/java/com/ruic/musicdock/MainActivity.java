package com.ruic.musicdock;

import android.annotation.SuppressLint;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.TextView;

import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.FileProvider;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

public class MainActivity extends AppCompatActivity {
    private WebView web;
    private View status;
    private TextView statusText;
    private Button retry;
    private boolean loading;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WindowCompat.setDecorFitsSystemWindows(getWindow(), true);
        setContentView(R.layout.activity_main);
        web = findViewById(R.id.web);
        status = findViewById(R.id.status);
        statusText = findViewById(R.id.statusText);
        retry = findViewById(R.id.retry);
        retry.setOnClickListener(view -> startApp());
        applySystemBars("dark");
        setupWebView();
        startApp();
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void setupWebView() {
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(false);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setTextZoom(100);
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, true);
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }
        web.addJavascriptInterface(new AndroidBridge(), "MusicDockAndroid");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                view.evaluateJavascript(
                    "window.MUSICDOCK_ANDROID=true;document.documentElement.classList.add('is-android');"
                        + "if(window.musicdockHandleBack&&document.documentElement.dataset.theme){"
                        + "window.MusicDockAndroid&&MusicDockAndroid.setTheme(document.documentElement.dataset.theme);}",
                    null
                );
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        web.setBackgroundColor(0xFF070908);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
    }

    private void applySystemBars(String theme) {
        boolean light = "light".equals(theme);
        int color = light ? Color.parseColor("#E7EBE6") : Color.parseColor("#070908");
        getWindow().setStatusBarColor(color);
        getWindow().setNavigationBarColor(color);
        WindowInsetsControllerCompat controller = WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        controller.setAppearanceLightStatusBars(light);
        controller.setAppearanceLightNavigationBars(light);
        web.setBackgroundColor(color);
        findViewById(android.R.id.content).setBackgroundColor(color);
    }

    private void startApp() {
        if (loading) return;
        loading = true;
        retry.setVisibility(View.GONE);
        status.setVisibility(View.VISIBLE);
        web.setVisibility(View.GONE);
        statusText.setText(R.string.starting);
        new Thread(this::boot, "musicdock-boot").start();
    }

    private void boot() {
        try {
            File home = new File(getFilesDir(), "musicdock");
            File music = new File(getExternalFilesDir(null), "MusicDock");
            if (!music.exists() && !music.mkdirs()) {
                music = new File(getFilesDir(), "MusicDock");
            }
            File webDir = new File(getFilesDir(), "web");
            copyAssetDir("web", webDir);
            if (!home.exists() && !home.mkdirs()) {
                throw new IllegalStateException("无法创建音乐坞数据目录");
            }
            if (!music.exists() && !music.mkdirs()) {
                throw new IllegalStateException("无法创建音乐保存目录");
            }

            PyObject entry = Python.getInstance().getModule("android_entry");
            int port = entry.callAttr("start_server", home.getAbsolutePath(), music.getAbsolutePath(), webDir.getAbsolutePath()).toInt();
            boolean ready = entry.callAttr("wait_ready", 45.0).toBoolean();
            if (!ready) {
                String detail = entry.callAttr("server_error").toString();
                throw new IllegalStateException(detail == null || detail.isEmpty() ? "本地服务没有启动" : detail);
            }
            String url = "http://127.0.0.1:" + port + "/";
            runOnUiThread(() -> {
                web.loadUrl(url);
                web.setVisibility(View.VISIBLE);
                status.setVisibility(View.GONE);
                loading = false;
            });
        } catch (Exception error) {
            String message = error.getMessage() == null ? error.toString() : error.getMessage();
            runOnUiThread(() -> {
                statusText.setText(getString(R.string.start_failed) + "\n" + message);
                retry.setVisibility(View.VISIBLE);
                loading = false;
            });
        }
    }

    private void copyAssetDir(String assetPath, File target) throws Exception {
        String[] children = getAssets().list(assetPath);
        if (children == null) return;
        if (children.length == 0) {
            copyAssetFile(assetPath, target);
            return;
        }
        if (!target.exists() && !target.mkdirs()) {
            throw new IllegalStateException("无法准备界面文件");
        }
        for (String child : children) {
            copyAssetDir(assetPath + "/" + child, new File(target, child));
        }
    }

    private void copyAssetFile(String assetPath, File target) throws Exception {
        File parent = target.getParentFile();
        if (parent != null && !parent.exists() && !parent.mkdirs()) {
            throw new IllegalStateException("无法准备界面文件");
        }
        try (InputStream input = getAssets().open(assetPath);
             OutputStream output = new FileOutputStream(target)) {
            byte[] buffer = new byte[16 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) {
                output.write(buffer, 0, read);
            }
        }
    }

    @Override
    public void onBackPressed() {
        if (web.getVisibility() == View.VISIBLE) {
            web.evaluateJavascript(
                "(function(){try{return window.musicdockHandleBack&&window.musicdockHandleBack()?1:0;}catch(e){return 0;}})()",
                value -> {
                    if ("1".equals(value)) {
                        return;
                    }
                    String current = web.getUrl();
                    boolean localApp = current != null && current.startsWith("http://127.0.0.1:");
                    if (!localApp && web.canGoBack()) {
                        web.goBack();
                        return;
                    }
                    MainActivity.super.onBackPressed();
                }
            );
            return;
        }
        super.onBackPressed();
    }

    private void installDownloadedApk(String path) {
        if (path == null || path.isEmpty()) return;
        File apk = new File(path);
        if (!apk.isFile()) return;
        try {
            String canonical = apk.getCanonicalPath();
            String files = getFilesDir().getCanonicalPath();
            String cache = getCacheDir().getCanonicalPath();
            if (!canonical.startsWith(files) && !canonical.startsWith(cache)) {
                return;
            }
        } catch (Exception ignored) {
            return;
        }
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            Intent permission = new Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:" + getPackageName())
            );
            startActivity(permission);
            return;
        }
        Uri uri = FileProvider.getUriForFile(this, getPackageName() + ".fileprovider", apk);
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(uri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(intent);
    }

    private class AndroidBridge {
        @JavascriptInterface
        public void setTheme(String theme) {
            runOnUiThread(() -> applySystemBars(theme));
        }

        @JavascriptInterface
        public void installUpdate(String path) {
            runOnUiThread(() -> installDownloadedApk(path));
        }
    }
}
