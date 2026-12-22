package com.powerlens.app;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * PowerLens Android 壳：一个全屏 WebView 加载打包进 assets 的同一套面板，
 * 通过 JavaScriptInterface 把本机实时采集的快照推给前端（无 HTTP、无网络权限）。
 */
public class MainActivity extends Activity {
    private WebView webView;
    private SnapshotCollector collector;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        collector = new SnapshotCollector(this);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#06090d"));
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowFileAccessFromFileURLs(true);
        settings.setAllowUniversalAccessFromFileURLs(true);
        settings.setBlockNetworkLoads(true); // 面板不加载任何外部资源，彻底断网
        webView.setWebViewClient(new WebViewClient());
        webView.addJavascriptInterface(new Bridge(), "PowerLensNative");

        setContentView(webView);
        webView.loadUrl("file:///android_asset/web/index.html");
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.removeJavascriptInterface("PowerLensNative");
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    public class Bridge {
        @android.webkit.JavascriptInterface
        public String snapshot() {
            try {
                return collector.snapshot();
            } catch (Throwable t) {
                return "{}";
            }
        }
    }
}