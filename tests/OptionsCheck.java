package com.android.server.display;

import java.io.IOException;
import java.util.ArrayDeque;
import java.util.Arrays;

public final class OptionsCheck {
    static AgentDisplayOptions parse(boolean suspended, String... args) {
        return AgentDisplayOptions.parse(new ArrayDeque<>(Arrays.asList(args))::poll, suspended);
    }

    static void require(boolean result) {
        if (!result) throw new AssertionError();
    }

    static void reject(boolean suspended, String... args) {
        try {
            parse(suspended, args);
            throw new AssertionError(Arrays.toString(args));
        } catch (IllegalArgumentException expected) {}
    }

    static void expired(long deadline, long now) {
        try {
            AgentDisplayOptions.remaining(deadline, now);
            throw new AssertionError();
        } catch (IOException expected) {}
    }

    public static void main(String[] args) throws Exception {
        String t = "--observation-timeout-ms", e = "--encoding";
        var a = parse(true);
        var b = parse(true, "committed", e, "webp_lossless", t, "10000");
        require(a.equals(new AgentDisplayOptions(5000, "png", null)));
        require(b.equals(new AgentDisplayOptions(10000, "webp_lossless", "committed")));
        require(parse(false, e, "rgba8888").timeout() == 5000);
        require(parse(false, t, "2147483647").timeout() == Integer.MAX_VALUE);
        require(parse(true, "produced", t, "1", e, "png").mode().equals("produced"));
        for (String bad : new String[]{"0", "-1", "+2", "1.5", "true", "2147483648", "", " 1"}) {
            reject(true, t, bad);
        }
        reject(false, "committed");
        reject(true, t);
        reject(true, e);
        reject(true, e, "PNG");
        reject(true, e, "png", e, "png");
        reject(true, t, "1", t, "2");
        reject(true, e, "png", "produced");
        reject(true, "--unknown", "1");
        long start = 4_000_000_000L;
        long d = AgentDisplayOptions.end(start, a.timeout(), Long.MAX_VALUE);
        require(AgentDisplayOptions.remaining(d, start + 1300) == 3700);
        require(AgentDisplayOptions.remaining(d, start + 1800) == 3200);
        expired(d, start + 5000);
        expired(d, start + 5100);
        long subscription = start + 1900;
        require(AgentDisplayOptions.end(start, b.timeout(), subscription) == subscription);
        expired(AgentDisplayOptions.end(start + 1800, a.timeout(), subscription), subscription);
        require(AgentDisplayOptions.remaining(AgentDisplayOptions.end(d, b.timeout(),
                Long.MAX_VALUE), d + 6000) == 4000);
        require(AgentDisplayOptions.remaining(start + 1800 + 5000, d) == 1800);
        require(AgentDisplayOptions.imageBytes(720, 1280) == 3686400);
        try {
            AgentDisplayOptions.imageBytes(Integer.MAX_VALUE, Integer.MAX_VALUE);
            throw new AssertionError();
        } catch (IOException expected) {}
        byte[] out = new byte[9];
        AgentDisplayOptions.pack(new int[]{0x80123456, 0x007f03ff}, out, 1);
        require(Arrays.equals(out, new byte[]{0,18,52,86,-128,127,3,-1,0}));
        System.out.println("Options, shared deadlines and RGBA packing passed");
    }
}
