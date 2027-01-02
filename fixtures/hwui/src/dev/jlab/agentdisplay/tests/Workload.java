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
import android.widget.ScrollView;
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
    private View alternative;
    private android.widget.TextView feedback;
    private android.app.Dialog overlay;
    private boolean delayUsed;

    private void feedback(String value) {
        feedback.setText(value);
        feedback.setBackgroundColor(value.isEmpty() ? Color.TRANSPARENT : Color.rgb(249, 115, 22));
        feedback.invalidate();
        advance(value.isEmpty() ? "message_hide" : "message_show", value.length());
    }

    private void overlay(boolean passthrough, boolean temporary) {
        overlay = new android.app.Dialog(this);
        overlay.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE);
        View surface = new View(this);
        if (passthrough) {
            overlay.getWindow().addFlags(WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                    | WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE);
            overlay.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND);
            surface.setBackgroundColor(Color.BLUE);
        } else {
            surface.setBackgroundColor(Color.rgb(34, 168, 84));
            surface.setOnClickListener(v -> {
                advance("popup_ack", 1);
                overlay.dismiss();
            });
        }
        overlay.setContentView(surface);
        overlay.getWindow().setWindowAnimations(0);
        overlay.setOnDismissListener(dialog -> advance("modal_closed", 1));
        overlay.getWindow().setLayout(420, 260);
        overlay.show();
        event("modal_open", 1);
        if (temporary) handler.postDelayed(overlay::dismiss, 1600);
    }

    @Override public boolean dispatchTouchEvent(MotionEvent event) {
        if (feedback != null && getIntent().getBooleanExtra("act_message", false)
                && event.getActionMasked() == MotionEvent.ACTION_DOWN) {
            getIntent().removeExtra("act_message");
            feedback("AD533-" + fixtureRun);
            handler.postDelayed(() -> feedback(""), 240);
        }
        return super.dispatchTouchEvent(event);
    }
    private Oracle oracle;
    private LinearLayout inserted;
    private EditText editor;
    private int slot;
    private int state;
    private int popupCount;
    private View wrongTarget;
    private String fixtureRun;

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
                + getDisplay().getDisplayId() + " " + slot + " " + name + " " + value + " " + state + " " + fixtureRun);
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
        fixtureRun = getIntent().getStringExtra("fixture_run");
        if (fixtureRun == null) fixtureRun = "standalone";
        state = (slot & 31) << 11;
        scene = getIntent().getStringExtra("scene");
        if (scene == null) scene = "W1";
        interval = "W2".equals(scene) ? 33 : 100;
        if (getIntent().getBooleanExtra("secure", false)) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        }
        root = new FrameLayout(this) {
            @Override public android.view.accessibility.AccessibilityNodeProvider getAccessibilityNodeProvider() {
                int delay = getIntent().getIntExtra("watch_delay", 0);
                if (delay > 0 && !delayUsed) {
                    for (StackTraceElement frame : Thread.currentThread().getStackTrace()) {
                        if (frame.getClassName().equals("android.view.AgentDisplayViewState")) {
                            delayUsed = true;
                            event("delay_begin", delay);
                            SystemClock.sleep(Math.min(delay, 900));
                            event("delay_end", delay);
                            break;
                        }
                    }
                }
                return super.getAccessibilityNodeProvider();
            }
        };
        root.setBackgroundColor(0xffd4e8ff);
        button = new View(this);
        button.setContentDescription("Fixture target");
        button.setBackgroundColor(Color.rgb(34, 168, 84));
        button.setOnClickListener(view -> {
            Main.record("workloadAck", ++ack);
            advance("tap_ack", ack);
        });
        if (!"W0".equals(scene)) {
            wrongTarget = new View(this);
            wrongTarget.setVisibility(View.GONE);
            wrongTarget.setBackgroundColor(Color.RED);
            wrongTarget.setOnClickListener(view -> advance("wrong_target_ack", ++ack));
            root.addView(wrongTarget, new FrameLayout.LayoutParams(340, 170, Gravity.CENTER));
            root.addView(button, new FrameLayout.LayoutParams(340, 170, Gravity.CENTER));
        }
        if (getIntent().getBooleanExtra("facts", false)) {
            feedback = new android.widget.TextView(this);
            FrameLayout banner = new FrameLayout(this);
            if (getIntent().getBooleanExtra("container", false)) {
                banner.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_ASSERTIVE);
            } else {
                feedback.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            }
            feedback.setTextColor(Color.BLACK);
            banner.addView(feedback, new FrameLayout.LayoutParams(400, 100));
            root.addView(banner, new FrameLayout.LayoutParams(400, 100, Gravity.BOTTOM));
            alternative = new View(this);
            alternative.setVisibility(View.GONE);
            alternative.setBackgroundColor(Color.rgb(34, 168, 84));
            alternative.setOnClickListener(v -> advance("alternative_ack", ++ack));
            root.addView(alternative, new FrameLayout.LayoutParams(200, 110, Gravity.TOP | Gravity.END));
        }
        oracle = new Oracle();
        FrameLayout.LayoutParams oracleLayout = new FrameLayout.LayoutParams(172, 16);
        oracleLayout.setMargins(12, 16, 0, 0);
        root.addView(oracle, oracleLayout);
        if (getIntent().getBooleanExtra("input", false)) {
            addInputFixture();
            root.setOnApplyWindowInsetsListener((view, insets) -> {
                event("ime_insets", insets.getInsets(android.view.WindowInsets.Type.ime()).bottom);
                return view.onApplyWindowInsets(insets);
            });
        }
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
            case "notice": feedback("AD533-" + fixtureRun); return;
            case "error":
                feedback.setError("AD533-" + fixtureRun);
                advance("error_set", 1);
                return;
            case "toast":
                android.widget.Toast.makeText(this, "AD533-" + fixtureRun,
                        android.widget.Toast.LENGTH_SHORT).show();
                event("toast_requested", 1);
                return;
            case "hide": feedback(""); return;
            case "modal": overlay(false, false); return;
            case "temporary": overlay(false, true); return;
            case "pass": overlay(true, false); return;
            case "paint": root.setBackgroundColor(Color.LTGRAY); break;
            case "move":
                button.setTranslationY(changed ? 180 : 0);
                break;
            case "swap":
                button.setTranslationY(changed ? 180 : 0);
                wrongTarget.setVisibility(changed ? View.VISIBLE : View.GONE);
                break;
            case "bounce":
                button.setTranslationY(180);
                event("same_turn_intermediate", 1);
                button.setTranslationY(0);
                changed = false;
                break;
            case "disable":
                if (alternative != null) alternative.setVisibility(changed ? View.VISIBLE : View.GONE);
                button.setEnabled(!changed);
                button.setBackgroundColor(changed ? Color.GRAY : Color.rgb(34, 168, 84));
                break;
            case "remove":
                if (alternative != null) alternative.setVisibility(changed ? View.VISIBLE : View.GONE);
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
        ScrollView scrolling = new ScrollView(this) {
            private int origin;
            private boolean churnStarted;

            @Override public boolean onInterceptTouchEvent(MotionEvent motion) {
                if (motion.getActionMasked() == MotionEvent.ACTION_DOWN && !churnStarted) {
                    int count = Math.min(40, getIntent().getIntExtra("act_churn", 0));
                    if (count > 0) {
                        churnStarted = true;
                        for (int i = 1; i <= count; i++) {
                            handler.postDelayed(() -> change("move"), 20L * i);
                        }
                    }
                }
                return super.onInterceptTouchEvent(motion);
            }

            @Override public boolean onTouchEvent(MotionEvent motion) {
                int action = motion.getActionMasked();
                boolean consumed = super.onTouchEvent(motion);
                if (action == MotionEvent.ACTION_DOWN) {
                    origin = getScrollY();
                } else if (action == MotionEvent.ACTION_UP && getScrollY() != origin) {
                    advance("swipe_ack", getScrollY());
                } else if (action == MotionEvent.ACTION_CANCEL) {
                    event("swipe_cancel", getScrollY());
                }
                return consumed;
            }

            @Override public void fling(int velocityY) {
                // End the fixture gesture at UP so its ACK has a deterministic offset.
            }

            @Override protected void onScrollChanged(int x, int y, int oldX, int oldY) {
                super.onScrollChanged(x, y, oldX, oldY);
                if (y != oldY) event("scroll_offset", y);
            }
        };
        LinearLayout contents = new LinearLayout(this);
        contents.setOrientation(LinearLayout.VERTICAL);
        for (int i = 0; i < 12; i++) {
            final int row = i;
            View item = new View(this);
            item.setBackgroundColor(i % 2 == 0 ? Color.CYAN : Color.BLUE);
            item.setOnClickListener(view -> advance("scroll_row_ack", row));
            contents.addView(item, new LinearLayout.LayoutParams(-1, 70));
        }
        scrolling.addView(contents);
        FrameLayout.LayoutParams scrollLayout = new FrameLayout.LayoutParams(
                320, 180, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        scrollLayout.bottomMargin = 130;
        root.addView(scrolling, scrollLayout);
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
            private int frames;
            private final Runnable produce = new Runnable() {
                @Override public void run() {
                    if (!surface.getHolder().getSurface().isValid()) return;
                    Canvas canvas = surface.getHolder().lockCanvas();
                    if (canvas != null) {
                        try {
                            canvas.drawColor(frames % 2 == 0 ? Color.RED : Color.YELLOW);
                        } finally {
                            surface.getHolder().unlockCanvasAndPost(canvas);
                        }
                        event("external_frame", ++frames);
                    }
                    handler.postDelayed(this, 100);
                }
            };

            @Override public void surfaceCreated(SurfaceHolder holder) { handler.post(produce); }
            @Override public void surfaceChanged(SurfaceHolder holder, int format, int w, int h) {}
            @Override public void surfaceDestroyed(SurfaceHolder holder) { handler.removeCallbacks(produce); }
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
        if (overlay != null) overlay.dismiss();
        super.onStop();
    }
}
