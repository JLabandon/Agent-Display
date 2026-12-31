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
                phase.subscribe();
                phase.think(1, true);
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
            f.backend("frame");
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
            f.demand.finish(f.monitor, lease);
        }
        final AgentDisplayDemand.Lease fresh;
        synchronized (f.monitor) {
            require(f.demand.activeId() == null);
            f.phase.finishAct(action, "act");
            fresh = f.demand.admit("post", f.phase.pull(4, "act"));
        }
        f.demand.finish(f.monitor, lease);
        synchronized (f.monitor) {
            require(f.demand.activeId().equals("post"));
            f.demand.check(fresh);
        }
        f.demand.finish(f.monitor, fresh);
        require(f.effects.equals(List.of("frame", boundary)));
    }

    private static void observeInvalidation() throws IOException {
        var f = new Fixture(false);
        synchronized (f.monitor) {
            require(f.phase.nextPush() == null);
        }
        var pull = f.demand.admit("pull", f.phase.pull(1, null));
        try {
            f.backend("capture");
            f.phase.invalidate();
            f.demand.check(pull);
            require(f.phase.nextPush() == null);
        } finally {
            f.demand.finish(f.monitor, pull);
        }
        require(f.demand.activeId() == null && f.effects.equals(List.of("capture")));
    }

    private static void firstInputAndDisplayIsolation() throws IOException {
        var a = new Fixture(true);
        var b = new Fixture(true);
        var old = a.phase.nextPush();
        var action = a.phase.admitAct(2);
        a.phase.invalidate();
        require(a.phase.current(action));
        var neighbor = b.demand.admit("neighbor", b.phase.nextPush());
        phaseChanged(() -> a.demand.admit("late", old));
        b.demand.finish(b.monitor, neighbor);
        a.phase.finishAct(action, null);
        require(a.phase.pull(4, null).seq() == 4);
        a.phase.think(4, true);
        b.phase.admitAct(2);
        require(b.phase.nextPush() == null && a.phase.nextPush().seq() == 5);
    }

    private static void closeInFlight() throws IOException {
        var f = new Fixture(true);
        var lease = f.demand.admit("closing", f.phase.nextPush());
        f.phase.stop();
        try {
            phaseChanged(() -> f.demand.check(lease));
        } finally {
            f.demand.finish(f.monitor, lease);
        }
        require(f.demand.activeId() == null);
    }

    public static void main(String[] args) throws IOException {
        closeInFlight();
        queuedPush();
        runningBackend("SF capture");
        runningBackend("PNG encode");
        observeInvalidation();
        firstInputAndDisplayIsolation();
        System.out.println("6 demand/backend boundary scenarios passed");
    }
}
