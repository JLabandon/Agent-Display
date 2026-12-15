package dev.jlab.agentdisplay.tests;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.FrameLayout;

public final class Probe extends Activity {
    static Probe current;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private FrameLayout root;
    private Button button;
    private int tick;
    private int acknowledgement;

    private final Runnable update = new Runnable() {
        @Override public void run() {
            tick++;
            button.setTranslationX((tick % 12) * 2);
            root.setBackgroundColor((tick % 2 == 0) ? 0xffcbe4ff : 0xffe4ffd8);
            Main.record("tick", tick);
            handler.postDelayed(this, 33);
        }
    };

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        current = this;
        root = new FrameLayout(this);
        button = new Button(this);
        button.setTextColor(Color.BLACK);
        button.setText("ACK 0");
        button.setOnClickListener(view -> {
            acknowledgement++;
            button.setText("ACK " + acknowledgement);
            Main.record("ack", acknowledgement);
        });
        FrameLayout.LayoutParams position = new FrameLayout.LayoutParams(340, 170, Gravity.CENTER);
        root.addView(button, position);
        root.addOnLayoutChangeListener((view, left, top, right, bottom, oldLeft, oldTop,
                oldRight, oldBottom) -> Main.record("layout", right - left));
        root.getViewTreeObserver().addOnDrawListener(() -> Main.record("onDraw", tick));
        setContentView(root);
        Main.record("probeDisplay", getDisplay().getDisplayId());
    }

    void invalidateContent() {
        root.invalidate();
        root.requestLayout();
    }

    @Override protected void onStart() {
        super.onStart();
        Main.record("start", tick);
        handler.post(update);
    }

    @Override protected void onResume() {
        super.onResume();
        Main.record("resume", tick);
    }

    @Override protected void onPause() {
        Main.record("pause", tick);
        super.onPause();
    }

    @Override protected void onStop() {
        handler.removeCallbacks(update);
        Main.record("stop", tick);
        super.onStop();
    }

    @Override protected void onDestroy() {
        current = null;
        super.onDestroy();
    }
}
