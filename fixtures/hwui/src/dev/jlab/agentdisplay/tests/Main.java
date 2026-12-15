package dev.jlab.agentdisplay.tests;

import android.app.Activity;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.hardware.display.VirtualDisplayConfig;
import android.media.Image;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.util.Log;
import android.widget.TextView;

public final class Main extends Activity {
    static Main current;
    private ImageReader reader;
    private VirtualDisplay display;
    private HandlerThread consumer;

    static void record(String event, long value) {
        Log.i("AgentDisplayProbe", SystemClock.elapsedRealtimeNanos() + " " + event + " " + value);
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        current = this;
        TextView label = new TextView(this);
        label.setText("AgentDisplay public HWUI probe");
        setContentView(label);
        consumer = new HandlerThread("ProbeSink");
        consumer.start();
        reader = ImageReader.newInstance(720, 1280, PixelFormat.RGBA_8888, 3);
        reader.setOnImageAvailableListener(source -> {
            try (Image frame = source.acquireLatestImage()) {
                if (frame != null) record("sink", frame.getTimestamp());
            }
        }, new Handler(consumer.getLooper()));
        final VirtualDisplayConfig config = new VirtualDisplayConfig.Builder(
                "AgentDisplay-HWUI-Probe", 720, 1280, 320)
                .setSurface(reader.getSurface())
                .setRequestedRefreshRate(getIntent().getFloatExtra("refresh", 0))
                .setFlags(DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY
                        | DisplayManager.VIRTUAL_DISPLAY_FLAG_PRESENTATION)
                .build();
        display = getSystemService(DisplayManager.class).createVirtualDisplay(config);
        if (display == null) throw new IllegalStateException("Display creation failed");
        record("display", display.getDisplay().getDisplayId());
        record("modeMilliHz", Math.round(display.getDisplay().getRefreshRate() * 1000));
    }

    void attach(boolean attach) {
        display.setSurface(attach ? reader.getSurface() : null);
        record("surfaceRequested", attach ? 1 : 0);
    }

    void mark(int phase) {
        record("phase", phase);
        record("vdState", display.getDisplay().getState());
        record("modeMilliHz", Math.round(display.getDisplay().getRefreshRate() * 1000));
    }

    @Override protected void onDestroy() {
        current = null;
        if (display != null) display.release();
        if (reader != null) reader.close();
        if (consumer != null) consumer.quitSafely();
        super.onDestroy();
    }
}
