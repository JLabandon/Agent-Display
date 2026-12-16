package dev.jlab.agentdisplay.tests;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.graphics.HardwareRenderer;

public final class Control extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (intent.hasExtra("fixture_change")) {
            boolean didChange = Workload.stimulate(intent.getIntExtra("display", -1),
                    intent.getStringExtra("fixture_change"));
            setResultCode(didChange ? 1 : -1);
            return;
        }
        if (intent.hasExtra("surface") && Main.current != null) {
            Main.current.attach(intent.getBooleanExtra("surface", true));
            return;
        }
        if (intent.hasExtra("phase") && Main.current != null) {
            Main.current.mark(intent.getIntExtra("phase", -1));
            return;
        }
        boolean enabled = intent.getBooleanExtra("enabled", true);
        HardwareRenderer.setDrawingEnabled(enabled);
        Main.record("drawing", HardwareRenderer.isDrawingEnabled() ? 1 : 0);
        if (Probe.current != null) Probe.current.invalidateContent();
    }
}
