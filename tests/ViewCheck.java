package android.view;

public class ViewCheck {
    private static void check(String order, String expected) {
        var reply = new AgentDisplayViewPolicy.Completion();
        String actual = null;
        for (char event : order.toCharArray()) {
            String result = event == 'T' ? "TIMEOUT"
                    : reply.signal(event == 'C', event == 'P', event != 'X');
            if (result != null && reply.finish()) {
                if (actual != null) throw new AssertionError("Double reply");
                actual = result;
            }
        }
        if (!java.util.Objects.equals(actual, expected)) throw new AssertionError(order);
    }

    public static void main(String[] args) {
        for (String only : new String[]{"P", "C", "PP", "CC"}) check(only, null);
        for (String both : new String[]{"PC", "CP", "PPCCP", "CCPPC"}) check(both, "DRAWN");
        check("NCP", "NO_BUFFER");
        check("CNC", "NO_BUFFER");
        check("PTC", "TIMEOUT");
        check("CTP", "TIMEOUT");
        check("PXC", "PRODUCER_CHANGED");
        check("CXP", "PRODUCER_CHANGED");
        var first = new AgentDisplayViewPolicy.Completion();
        var second = new AgentDisplayViewPolicy.Completion();
        if (first.signal(false, true, true) != null || second.signal(true, false, true) != null
                || !first.finish() || first.signal(true, false, true) != null
                || !"DRAWN".equals(second.signal(false, true, true))) throw new AssertionError();
        for (int i = 0; i < 4; i++) {
            if (AgentDisplayViewPolicy.needsMarker((i & 1) != 0, (i & 2) != 0)
                    != (i == 3)) throw new AssertionError();
        }
        System.out.println("Frame signal ordering, failures, isolation and marker gating passed");
        for (int mask = 0; mask < 32; mask++) {
            boolean actual = AgentDisplayViewPolicy.retain((mask & 1) != 0, (mask & 2) != 0,
                    (mask & 4) != 0, (mask & 8) != 0, (mask & 16) != 0);
            if (actual != (mask == 1)) throw new AssertionError();
        }
        for (String status : new String[]{"DRAWN", "TIMEOUT", "WINDOW_GONE"}) {
            var old = new AgentDisplayViewPolicy.Completion();
            var next = new AgentDisplayViewPolicy.Completion();
            if (!old.finish() || old.finish() || next.isDone() || !next.finish()) {
                throw new AssertionError(status);
            }
        }
        System.out.println("Sensitive-source filter and isolated one-shot completion passed");
    }
}
