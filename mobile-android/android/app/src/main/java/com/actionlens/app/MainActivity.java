package com.actionlens.app;

import android.content.ContentResolver;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.util.Base64;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import com.getcapacitor.BridgeActivity;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;

public class MainActivity extends BridgeActivity {
    private static final int MAX_PDF_BYTES = 12 * 1024 * 1024;
    private String pendingShareJson = null;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        handleShareIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShareIntent(intent);
        dispatchPendingShare();
    }

    @Override
    public void onStart() {
        super.onStart();
        if (this.bridge != null && this.bridge.getWebView() != null) {
            WebView wv = this.bridge.getWebView();
            wv.postDelayed(this::dispatchPendingShare, 600);
        }
    }

    private void handleShareIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        String type = intent.getType();
        if (!Intent.ACTION_SEND.equals(action) || type == null) return;

        try {
            JSONObject payload = new JSONObject();
            String subject = intent.getStringExtra(Intent.EXTRA_SUBJECT);
            String text = intent.getStringExtra(Intent.EXTRA_TEXT);

            if ("application/pdf".equalsIgnoreCase(type)) {
                Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
                if (uri != null) {
                    byte[] bytes = readUriBytes(uri, MAX_PDF_BYTES);
                    if (bytes != null && bytes.length > 0) {
                        payload.put("type", "pdf");
                        payload.put("filename", queryDisplayName(uri));
                        payload.put("base64", Base64.encodeToString(bytes, Base64.NO_WRAP));
                        pendingShareJson = payload.toString();
                        return;
                    }
                }
            }

            if (text != null || subject != null) {
                payload.put("type", "text");
                if (subject != null) payload.put("title", subject);
                if (text != null) payload.put("text", text);
                pendingShareJson = payload.toString();
            }
        } catch (Exception ignored) {
        }
    }

    private void dispatchPendingShare() {
        if (pendingShareJson == null || this.bridge == null || this.bridge.getWebView() == null) return;
        final String json = pendingShareJson;
        pendingShareJson = null;

        final String js = "(function(p){" +
            "window.__ACTIONLENS_PENDING_SHARE__ = p;" +
            "window.dispatchEvent(new CustomEvent('actionlens-native-share', { detail: p }));" +
            "})(" + json + ");";

        this.bridge.getWebView().post(() ->
            this.bridge.getWebView().evaluateJavascript(js, null)
        );
    }

    private String queryDisplayName(Uri uri) {
        String name = "Shared.pdf";
        ContentResolver resolver = getContentResolver();
        try (Cursor cursor = resolver.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) {
                    String found = cursor.getString(idx);
                    if (found != null && !found.trim().isEmpty()) name = found.trim();
                }
            }
        } catch (Exception ignored) {
        }
        return name;
    }

    private byte[] readUriBytes(Uri uri, int maxBytes) {
        try (InputStream in = getContentResolver().openInputStream(uri);
             ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            if (in == null) return null;
            byte[] buf = new byte[8192];
            int total = 0;
            int n;
            while ((n = in.read(buf)) != -1) {
                total += n;
                if (total > maxBytes) return null;
                out.write(buf, 0, n);
            }
            return out.toByteArray();
        } catch (Exception e) {
            return null;
        }
    }
}
