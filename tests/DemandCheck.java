package com.android.server.display;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

final class DemandCheck {
    private static void require(boolean condition) {
        if (!condition) throw new AssertionError("unexpected renderer demand");
    }

    private static void phaseChanged(Operation operation) throws IOException {
        try {
            operation.run();
        } catch (IOException error) {
            require("PHASE_CHANGED".equals(error.getMessage()));
            return;
        }
        throw new AssertionError("stale lifecycle admitted");
    }

    @FunctionalInterface
    private interface Operation { void run() throws IOException; }

    private static final class Fixture {
        final Object monitor = new Object();
        final AgentDisplayPhase phase = new AgentDisplayPhase();
        final AgentDisplayDemand demand = new AgentDisplayDemand(phase);
        final List<String> effects = new ArrayList<>();

        Fixture(boolean think) {
            if (think) {
                phase.connect(true);
                phase.think(1, 0, 0, 0, true);
            }
        }

        void backend(String operation) {
            require(!Thread.holdsLock(monitor));
            effects.add(operation);
        }
    }

    private static void queuedPush() throws IOException {
        var f = new Fixture(true);
        synchronized (f.monitor) {
            var queued = f.phase.nextPush();
            f.phase.admitAct(2);
            phaseChanged(() -> f.demand.admit("queued", queued));
            require(f.demand.activeId() == null && f.effects.isEmpty());
        }
    }

    private static void runningBackend(String boundary) throws IOException {
        final var f = new Fixture(true);
        final AgentDisplayDemand.Lease lease;
        synchronized (f.monitor) {
            lease = f.demand.admit("old", f.phase.nextPush());
            f.demand.check(lease);
        }
        final AgentDisplayPhase.Ticket action;
        try {
            f.backend("wake");
            synchronized (f.monitor) {
                f.demand.check(lease);
            }
            f.backend(boundary);
            synchronized (f.monitor) {
                // Completion arrives while ACT is executing.
                action = f.phase.admitAct(2);
                phaseChanged(() -> f.demand.check(lease));
            }
        } finally {
            f.demand.finish(f.monitor, lease, () -> f.backend("suspend"));
        }
        final AgentDisplayDemand.Lease fresh;
        synchronized (f.monitor) {
            require(f.demand.activeId() == null);
            f.phase.finishAct(action, "act", false);
            fresh = f.demand.admit("post", f.phase.pull(4, "act"));
        }
        f.demand.finish(f.monitor, lease, () -> f.backend("stale-cleanup"));
        synchronized (f.monitor) {
            require(f.demand.activeId().equals("post"));
            f.demand.check(fresh);
        }
        f.demand.finish(f.monitor, fresh, () -> f.backend("post-suspend"));
        require(f.effects.equals(List.of("wake", boundary, "suspend", "post-suspend")));
    }

    private static void observeRevisionChange() throws IOException {
        var f = new Fixture(false);
        synchronized (f.monitor) {
            require(f.phase.nextPush() == null);
        }
        var pull = f.demand.admit("pull", f.phase.pull(1, null));
        try {
            f.backend("capture");
            require(!AgentDisplayDemand.sameSnapshot("A", "B", 1, 2, 2));
            require(!AgentDisplayDemand.sameSnapshot("A", "A", 1, 3, 3));
            require(AgentDisplayDemand.sameSnapshot("B", "B", 2, 2, 2));
            require(f.phase.nextPush() == null);
        } finally {
            f.demand.finish(f.monitor, pull, () -> f.backend("suspend"));
        }
        require(f.demand.activeId() == null && f.effects.equals(List.of("capture", "suspend")));
    }

    private static void firstInputAndDisplayIsolation() throws IOException {
        var a = new Fixture(true);
        var b = new Fixture(true);
        var old = a.phase.nextPush();
        var action = a.phase.admitAct(2);
        require(!a.phase.inputCurrent(action, 4, 5, true, true));
        var neighbor = b.demand.admit("neighbor", b.phase.nextPush());
        phaseChanged(() -> a.demand.admit("late", old));
        b.demand.finish(b.monitor, neighbor, () -> b.backend("suspend"));
        a.phase.finishAct(action, null, false);
        require(a.phase.pull(4, null).seq() == 4);
        a.phase.think(4, 5, 5, 0, true);
        b.phase.admitAct(2);
        require(b.phase.nextPush() == null && a.phase.nextPush().seq() == 5);
    }

    public static void main(String[] args) throws IOException {
        queuedPush();
        runningBackend("SF capture");
        runningBackend("PNG encode");
        observeRevisionChange();
        firstInputAndDisplayIsolation();
        System.out.println("5 demand/backend boundary scenarios passed");
    }
}
