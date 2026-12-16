package dev.jlab.agentdisplay.tests;

import android.os.Handler;
import android.os.Looper;

/** Independent start/stop-scoped subscription used for the lifecycle control. */
public final class LifecycleWorkload extends Workload {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private int emissions;
    private final Runnable subscriber = new Runnable() {
        @Override public void run() {
            event("subscription_tick", ++emissions);
            handler.postDelayed(this, 100);
        }
    };

    @Override protected void onStart() {
        super.onStart();
        event("subscription_active", emissions);
        handler.post(subscriber);
    }

    @Override protected void onStop() {
        handler.removeCallbacks(subscriber);
        event("subscription_inactive", emissions);
        super.onStop();
    }
}
