package com.android.server.display;

public class PhaseCheck {
    static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    public static void main(String[] args) {
        var rules = new AgentDisplayFacts("0222110", 2);
        for (var kind : AgentDisplayFacts.Kind.values()) {
            var phase = new AgentDisplayPhase();
            phase.subscribe();
            phase.capturing(phase.pull(1, null));
            boolean immediate = switch (kind) {
                case BLOCKED, LOST, MOVED -> true;
                default -> false;
            };
            if (rules.immediate(kind)) phase.invalidate();
            check(!phase.pending());
            phase.think(1, true);
            check(phase.pending() == immediate);
            var push = phase.nextPush();
            phase.capturing(push);
            for (int i = 0; i < 100; i++) if (rules.immediate(kind)) phase.invalidate();
            check(phase.pending() == immediate);
            phase.capturing(push);
            check(!phase.pending());
            var input = phase.admitAct(2);
            phase.invalidate();
            check(!phase.pending() && phase.current(input) && !phase.current(push));
            phase.finishAct(input, "a");
            phase.capturing(phase.pull(4, "a"));
            phase.think(4, false);
            phase.invalidate();
            check(!phase.pending());
            phase.stop();
            check(!phase.current(input));
        }
        var source = new AgentDisplayWindowEpoch(9);
        source.pipe = "TIMEOUT";
        check(source.stamp() == null);
        String digest = "WIDGET:" + "a".repeat(64);
        check(source.receive(9, 1, digest) == AgentDisplayWindowEpoch.Receipt.FIRST);
        check(source.stamp().supported());
        check(source.receive(9, 1, digest) == AgentDisplayWindowEpoch.Receipt.STALE);
        check(source.receive(8, 2, digest) == AgentDisplayWindowEpoch.Receipt.STALE);
        check(source.receive(9, 3, digest) == AgentDisplayWindowEpoch.Receipt.GAP);
        source.receive(9, 2, "UNSUPPORTED");
        check(!source.stamp().supported());
        source.retire();
        check(source.receive(9, 3, digest) == AgentDisplayWindowEpoch.Receipt.STALE);
        check(source.stamp() == null);
        System.out.println("Phase, coalescing, enrollment and retirement passed");
    }
}
