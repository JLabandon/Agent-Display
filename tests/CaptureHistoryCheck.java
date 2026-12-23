package com.android.server.display;

import java.util.Map;

/** Inject one live-region update between the two samples of a single Pull. */
public final class CaptureHistoryCheck {
    public static void main(String[] args) throws Exception {
        var phase = new AgentDisplayPhase();
        var demand = new AgentDisplayDemand(phase);
        var lease = demand.admit("pull", phase.pull(1, null));
        var facts = new AgentDisplayFacts("0222110", 16);
        var source = new AgentDisplayWindowEpoch(1);
        String digest = "WIDGET:" + "c".repeat(64);
        source.receive(1, 1, digest);
        source.targets = Map.of(5, new AgentDisplayFacts.Target(5, 1, 0, 0, 20, 20));
        var targets = source.targets;
        var kind = AgentDisplayFacts.Kind.MESSAGE;
        var journal = new AgentDisplayJournal(32);
        long baseline = journal.revision();
        for (int attempt = 1; attempt <= 2; attempt++) {
            demand.check(lease);
            var before = source.stamp();
            if (attempt == 1) {
                if (source.receive(1, 2, digest) != AgentDisplayWindowEpoch.Receipt.REPEATED
                        || facts.immediate(kind)) throw new AssertionError("Unexpected revision");
                facts.retain(10, 1, 8, phase.stage().name(), kind, "notice");
            }
            boolean stable = AgentDisplayDemand.sameSnapshot(before, source.stamp(),
                    baseline, journal.revision(), journal.revision());
            if (stable != (attempt == 2) || !source.stamp().supported()
                    || source.targets != targets || journal.revision() != baseline) {
                throw new AssertionError("Invalid sampling decision");
            }
            if (!stable) continue;
            demand.finish(new Object(), lease, () -> {});
            var item = facts.history.getFirst();
            System.out.println(attempt + " " + baseline + " " + facts.watermark + " "
                    + item.id() + " " + item.phase() + " " + item.text());
        }
    }
}
