package android.view;

public class ViewCheck {
    public static void main(String[] args) {
        for (int mask = 0; mask < 32; mask++) {
            boolean actual = AgentDisplayViewPolicy.retain((mask & 1) != 0, (mask & 2) != 0,
                    (mask & 4) != 0, (mask & 8) != 0, (mask & 16) != 0);
            if (actual != (mask == 1)) throw new AssertionError();
        }
        for (String first : new String[]{"DRAWN", "TIMEOUT", "WINDOW_GONE"}) {
            var old = new AgentDisplayViewPolicy.Completion();
            var next = new AgentDisplayViewPolicy.Completion();
            if (!old.finish() || old.finish() || next.isDone() || !next.finish()) {
                throw new AssertionError(first);
            }
        }
        System.out.println("Sensitive-source filter and isolated one-shot completion passed");
    }
}
