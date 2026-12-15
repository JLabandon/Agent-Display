package dev.jlab.agentdisplay.tests;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.FrameLayout;

import java.util.Random;

/** Native View workload with no renderer controls. */
public final class Workload extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private FrameLayout root;
    private Button button;
    private boolean started;
    private int ticks;
    private int ack;
    private int interval = 33;
    private String scene;
    private final Random random = new Random(42);
    private long nextChange;
    private boolean changed;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (!started) return;
            ticks++;
            Main.record("business", ticks);
            if ("W2".equals(scene)) {
                // Pixel change with the actionable geometry held constant.
                root.setBackgroundColor(ticks % 2 == 0 ? 0xffd4e8ff : 0xffe4f8e4);
            }
            if ("W3".equals(scene) && SystemClock.uptimeMillis() >= nextChange) {
                change("move");
                nextChange = SystemClock.uptimeMillis() + 1200 + random.nextInt(2000);
            }
            handler.postDelayed(this, interval);
        }
    };

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        scene = getIntent().getStringExtra("scene");
        if (scene == null) scene = "W1";
        interval = "W2".equals(scene) ? 33 : 100;
        if (getIntent().getBooleanExtra("secure", false)) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        }
        root = new FrameLayout(this);
        root.setBackgroundColor(0xffd4e8ff);
        button = new Button(this);
        button.setText("ACK 0");
        button.setTextColor(Color.BLACK);
        button.setOnClickListener(view -> {
            button.setText("ACK " + ++ack);
            root.setBackgroundColor(Color.rgb(60, Math.min(240, 85 + ack * 35), 195));
            Main.record("workloadAck", ack);
        });
        if (!"W0".equals(scene)) {
            root.addView(button, new FrameLayout.LayoutParams(340, 170, Gravity.CENTER));
        }
        root.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) ->
                Main.record("workloadLayout", r - l));
        setContentView(root);
        Main.record("workloadDisplay", getDisplay().getDisplayId());
    }

    @Override protected void onStart() {
        super.onStart();
        started = true;
        Main.record("workloadStart", ticks);
        nextChange = SystemClock.uptimeMillis() + 1500 + random.nextInt(1500);
        handler.post(tick);
        int delay = getIntent().getIntExtra("change_ms", -1);
        final String kind = getIntent().getStringExtra("change");
        if (delay >= 0 && kind != null) {
            handler.postDelayed(() -> change(kind), delay);
        }
    }

    private void change(String kind) {
        changed = !changed;
        switch (kind) {
            case "move":
                button.setTranslationY(changed ? 180 : 0);
                break;
            case "disable":
                button.setEnabled(!changed);
                break;
            case "remove":
                button.setVisibility(changed ? View.GONE : View.VISIBLE);
                break;
            case "popup":
                new AlertDialog.Builder(this).setMessage("Fixture popup")
                        .setPositiveButton("Dismiss", (dialog, which) -> {}).show();
                break;
            default:
                throw new IllegalArgumentException(kind);
        }
        Main.record("workloadChange", changed ? 1 : 0);
    }

    @Override protected void onPause() {
        Main.record("workloadPause", ticks);
        super.onPause();
    }

    @Override protected void onStop() {
        started = false;
        handler.removeCallbacksAndMessages(null);
        Main.record("workloadStop", ticks);
        super.onStop();
    }
}
