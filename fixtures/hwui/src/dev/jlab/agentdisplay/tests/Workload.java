package dev.jlab.agentdisplay.tests;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.inputmethod.InputMethodManager;
import android.view.View;
import android.view.WindowManager;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.util.Log;
import android.widget.FrameLayout;

import java.util.Random;

/** Native View workload with no renderer controls. */
public class Workload extends Activity {
    private static final android.util.SparseArray<Workload> ACTIVE = new android.util.SparseArray<>();

    static boolean stimulate(int display, String kind) {
        Workload workload = ACTIVE.get(display);
        if (workload == null) return false;
        workload.change(kind);
        return true;
    }
    private final Handler handler = new Handler(Looper.getMainLooper());
    private FrameLayout root;
    private View button;
    private Oracle oracle;
    private LinearLayout inserted;
    private EditText editor;
    private int slot;
    private int state;
    private int popupCount;
    private float touchX;

    private final class Oracle extends View {
        private final Paint paint = new Paint();

        Oracle() {
            super(Workload.this);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        @Override protected void onDraw(Canvas canvas) {
            paint.setColor(Color.rgb(222, 36, 180));
            canvas.drawRect(0, 0, 12, 16, paint);
            for (int i = 0; i < 16; i++) {
                paint.setColor((state & (1 << i)) != 0 ? Color.WHITE : Color.BLACK);
                canvas.drawRect(12 + 10 * i, 0, 22 + 10 * i, 16, paint);
            }
        }
    }

    protected final void event(String name, int value) {
        Log.i("AgentDisplayFixture", android.os.SystemClock.elapsedRealtimeNanos() + " "
                + getDisplay().getDisplayId() + " " + slot + " " + name + " " + value + " " + state);
    }

    private void advance(String name, int value) {
        state = (state + 1) & 0xffff;
        oracle.invalidate();
        event(name, value);
    }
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
            event("heartbeat", ticks);
            if (getIntent().getBooleanExtra("repeat_notice", false)) {
                root.sendAccessibilityEvent(
                        android.view.accessibility.AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED);
            }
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

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        slot = getIntent().getIntExtra("slot", 0);
        state = (slot & 31) << 11;
        scene = getIntent().getStringExtra("scene");
        if (scene == null) scene = "W1";
        interval = "W2".equals(scene) ? 33 : 100;
        if (getIntent().getBooleanExtra("secure", false)) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        }
        root = new FrameLayout(this);
        root.setBackgroundColor(0xffd4e8ff);
        button = new View(this);
        button.setContentDescription("Fixture target");
        button.setBackgroundColor(Color.rgb(34, 168, 84));
        button.setOnClickListener(view -> {
            Main.record("workloadAck", ++ack);
            advance("tap_ack", ack);
        });
        if (!"W0".equals(scene)) {
            root.addView(button, new FrameLayout.LayoutParams(340, 170, Gravity.CENTER));
        }
        oracle = new Oracle();
        FrameLayout.LayoutParams oracleLayout = new FrameLayout.LayoutParams(172, 16);
        oracleLayout.setMargins(12, 16, 0, 0);
        root.addView(oracle, oracleLayout);
        if (getIntent().getBooleanExtra("input", false)) addInputFixture();
        if ("Surface".equals(scene)) addExternalSurface();
        root.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> {
            Main.record("workloadLayout", r - l);
            event("layout", r - l);
        });
        setContentView(root);
        Main.record("workloadDisplay", getDisplay().getDisplayId());
        event("create", 0);
    }

    @Override protected void onStart() {
        super.onStart();
        started = true;
        ACTIVE.put(getDisplay().getDisplayId(), this);
        Main.record("workloadStart", ticks);
        event("start", ticks);
        nextChange = SystemClock.uptimeMillis() + 1500 + random.nextInt(1500);
        handler.post(tick);
        int delay = getIntent().getIntExtra("change_ms", -1);
        final String kind = getIntent().getStringExtra("change");
        if (delay >= 0 && kind != null) {
            final int count = getIntent().getIntExtra("change_count", 1);
            final int spacing = getIntent().getIntExtra("change_spacing_ms", 150);
            for (int i = 0; i < Math.min(count, 64); i++) {
                handler.postDelayed(() -> change(kind), delay + (long) i * spacing);
            }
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
                button.setBackgroundColor(changed ? Color.GRAY : Color.rgb(34, 168, 84));
                break;
            case "remove":
                button.setVisibility(changed ? View.GONE : View.VISIBLE);
                break;
            case "popup":
                new AlertDialog.Builder(this).setMessage("Fixture popup")
                        .setPositiveButton("Dismiss", (dialog, which) -> advance("popup_ack", 1))
                        .show();
                popupCount++;
                break;
            case "insert":
                if (inserted == null) {
                    inserted = new LinearLayout(this);
                    final View row = new View(this);
                    row.setBackgroundColor(Color.BLUE);
                    row.setOnClickListener(view -> advance("row_ack", 1));
                    inserted.addView(row, new LinearLayout.LayoutParams(260, 85));
                    root.addView(inserted, new FrameLayout.LayoutParams(260, 85, Gravity.TOP));
                } else {
                    root.removeView(inserted);
                    inserted = null;
                }
                break;
            case "ime":
                if (editor != null) {
                    editor.requestFocus();
                    getSystemService(InputMethodManager.class).showSoftInput(editor, InputMethodManager.SHOW_IMPLICIT);
                }
                break;
            default:
                throw new IllegalArgumentException(kind);
        }
        Main.record("workloadChange", changed ? 1 : 0);
        advance("change_" + kind, "popup".equals(kind) ? popupCount : changed ? 1 : 0);
    }

    private void addInputFixture() {
        View pad = new View(this);
        pad.setBackgroundColor(Color.CYAN);
        FrameLayout.LayoutParams padLayout = new FrameLayout.LayoutParams(320, 120, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        padLayout.bottomMargin = 190;
        root.addView(pad, padLayout);
        pad.setOnTouchListener((view, motion) -> {
            if (motion.getActionMasked() == MotionEvent.ACTION_DOWN) {
                touchX = motion.getX();
            } else if (motion.getActionMasked() == MotionEvent.ACTION_UP
                    && Math.abs(motion.getX() - touchX) > 60) {
                advance("swipe_ack", 1);
            } else if (motion.getActionMasked() == MotionEvent.ACTION_CANCEL) {
                event("swipe_cancel", 1);
            }
            return true;
        });
        editor = new EditText(this);
        editor.setSingleLine(true);
        editor.setHint("Fixture editor");
        root.setFocusableInTouchMode(true);
        root.requestFocus();
        root.addView(editor, new FrameLayout.LayoutParams(400, 110,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL));
        editor.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            @Override public void onTextChanged(CharSequence s, int start, int before, int count) {}
            @Override public void afterTextChanged(Editable text) {
                advance("text_ack", text.length());
            }
        });
    }

    private void addExternalSurface() {
        SurfaceView surface = new SurfaceView(this);
        FrameLayout.LayoutParams layout = new FrameLayout.LayoutParams(200, 100, Gravity.BOTTOM);
        root.addView(surface, layout);
        surface.getHolder().addCallback(new SurfaceHolder.Callback() {
            @Override public void surfaceCreated(SurfaceHolder holder) {
                Canvas canvas = holder.lockCanvas();
                if (canvas != null) {
                    try {
                        canvas.drawColor(Color.RED);
                    } finally {
                        holder.unlockCanvasAndPost(canvas);
                    }
                    event("external_frame", 1);
                }
            }
            @Override public void surfaceChanged(SurfaceHolder holder, int format, int w, int h) {}
            @Override public void surfaceDestroyed(SurfaceHolder holder) {}
        });
    }

    @Override protected void onPause() {
        Main.record("workloadPause", ticks);
        event("pause", ticks);
        super.onPause();
    }

    @Override protected void onStop() {
        started = false;
        int displayId = getDisplay().getDisplayId();
        if (ACTIVE.get(displayId) == this) ACTIVE.remove(displayId);
        handler.removeCallbacksAndMessages(null);
        Main.record("workloadStop", ticks);
        event("stop", ticks);
        super.onStop();
    }
}
