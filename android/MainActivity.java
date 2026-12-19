package io.conway.companion;

import android.app.Activity;
import android.app.NotificationManager;
import android.content.*;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.*;
import android.widget.*;

import static android.view.ViewGroup.LayoutParams.MATCH_PARENT;
import static android.view.ViewGroup.LayoutParams.WRAP_CONTENT;

/** A streamlined local setup guide. Only Android Settings can authorize debugging or scan an ADB QR code. */
public class MainActivity extends Activity {
    private enum Page { HOME, DEVELOP, DEBUG, SCAN, FINISH, RECONNECT, ALERTS, HELP }
    private Page current, setup;
    private boolean usb, codeMode, launchedSettings, fromReconnect, updatingPrefs;
    private float density;
    private SharedPreferences prefs;
    private LinearLayout body, nav;
    private ScrollView scroll;
    private int canvas, surface, ink, muted, accent, tint, edge, buttonInk;
    private static final boolean WIFI_SUPPORTED = Build.VERSION.SDK_INT >= 30;
    private static final String OPEN_ALERTS = "io.conway.companion.ALERTS";

    private int dp(int n) { return Math.round(n * density); }

    private Page parsePage(String name, Page fallback, boolean setupOnly) {
        if (name == null) return fallback;
        if ("CODE".equals(name)) {
            if (setupOnly && usb) return fallback;
            codeMode = true;
            return Page.SCAN;
        }
        try {
            Page p = Page.valueOf(name);
            if (setupOnly && (p == Page.HELP || p == Page.ALERTS)) return fallback;
            if (setupOnly && usb && (p == Page.SCAN || p == Page.RECONNECT)) return fallback;
            return p;
        } catch (IllegalArgumentException ignored) {
            return fallback;
        }
    }

    private LinearLayout.LayoutParams params(int width, int height, int top) {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(width, height);
        p.topMargin = dp(top);
        return p;
    }

    private GradientDrawable shape(int color, int radius, boolean outline) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(dp(radius));
        if (outline) g.setStroke(dp(1), edge);
        return g;
    }

    private LinearLayout group(LinearLayout parent, boolean row, int gap) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(row ? LinearLayout.HORIZONTAL : LinearLayout.VERTICAL);
        if (row) box.setGravity(Gravity.CENTER_VERTICAL);
        parent.addView(box, params(MATCH_PARENT, WRAP_CONTENT, gap));
        return box;
    }

    private LinearLayout card(int bg) {
        LinearLayout box = group(body, false, 16);
        box.setPadding(dp(18), dp(16), dp(18), dp(16));
        box.setBackground(shape(bg, 20, bg == surface));
        return box;
    }

    private TextView text(LinearLayout parent, String value, int size, int color, boolean bold, int gap) {
        TextView t = new TextView(this);
        t.setText(value);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setIncludeFontPadding(false);
        t.setLineSpacing(dp(3), 1);
        if (bold) {
            t.setTypeface(Typeface.DEFAULT_BOLD);
            t.setLetterSpacing(size >= 20 ? -0.035f : -0.012f);
        }
        parent.addView(t, params(WRAP_CONTENT, WRAP_CONTENT, gap));
        return t;
    }

    private void title(String heading, String detail) {
        TextView h = text(body, heading, 28, ink, true, 16);
        if (Build.VERSION.SDK_INT >= 28) h.setAccessibilityHeading(true);
        text(body, detail, 15, muted, false, 8);
    }

    private ImageView icon(LinearLayout parent, int resource, int size, int color) {
        ImageView image = new ImageView(this);
        image.setImageResource(resource);
        if (color != 0) image.setColorFilter(color);
        parent.addView(image, params(dp(size), dp(size), 0));
        return image;
    }

    private void clickable(View view, int bg, int radius, boolean outline, Runnable action) {
        view.setBackground(new RippleDrawable(ColorStateList.valueOf(0x3055baa4),
            shape(bg, radius, outline), shape(Color.WHITE, radius, false)));
        view.setFocusable(true);
        view.setOnClickListener(v -> action.run());
    }

    private void action(String label, boolean primary, Runnable click) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setTypeface(Typeface.DEFAULT_BOLD);
        button.setTextSize(16);
        button.setText(label);
        button.setTextColor(primary ? buttonInk : accent);
        button.setLetterSpacing(0);
        button.setStateListAnimator(null);
        button.setMinHeight(dp(52));
        clickable(button, primary ? accent : surface, 15, !primary, click);
        button.setPadding(dp(14), dp(12), dp(14), dp(12));
        body.addView(button, params(MATCH_PARENT, WRAP_CONTENT, primary ? 20 : 10));
    }

    private void link(String label, Runnable click) {
        Button button = new Button(this);
        button.setText(label);
        button.setAllCaps(false);
        button.setTextSize(15);
        button.setLetterSpacing(0);
        button.setTextColor(accent);
        button.setStateListAnimator(null);
        button.setMinHeight(dp(48));
        clickable(button, Color.TRANSPARENT, 14, false, click);
        body.addView(button, params(MATCH_PARENT, WRAP_CONTENT, 6));
    }

    private void option(int image, String name, String detail, Runnable click) {
        LinearLayout row = group(body, true, 12);
        clickable(row, surface, 18, true, click);
        row.setPadding(dp(15), dp(16), dp(14), dp(16));
        ImageView tile = icon(row, image, 42, accent);
        tile.setBackground(shape(tint, 13, false));
        tile.setPadding(dp(10), dp(10), dp(10), dp(10));
        LinearLayout copy = group(row, false, 0);
        copy.setLayoutParams(new LinearLayout.LayoutParams(0, WRAP_CONTENT, 1));
        copy.setPadding(dp(14), 0, dp(8), 0);
        text(copy, name, 17, ink, true, 0);
        text(copy, detail, 14, muted, false, 4);
        icon(row, R.drawable.next, 18, muted);
    }

    private void tab(Page page, int image, String name) {
        boolean active = current == page || (page == Page.HOME && inSetup());
        LinearLayout item = group(nav, false, 0);
        item.setGravity(Gravity.CENTER);
        item.setLayoutParams(new LinearLayout.LayoutParams(0, WRAP_CONTENT, 1));
        clickable(item, Color.TRANSPARENT, 22, false, () -> go(page == Page.HOME ? setup : page));
        item.setSelected(active);
        item.setContentDescription(name);
        item.setPadding(0, dp(6), 0, dp(7));
        ImageView img = icon(item, image, 32, active ? accent : muted);
        img.setLayoutParams(params(dp(60), dp(32), 0));
        img.setPadding(0, dp(5), 0, dp(5));
        if (active) img.setBackground(shape(tint, 18, false));
        text(item, name, 12, active ? accent : muted, active, 3);
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        density = getResources().getDisplayMetrics().density;
        prefs = getSharedPreferences("conway", MODE_PRIVATE);
        usb = !WIFI_SUPPORTED || prefs.getBoolean("usb", false);
        codeMode = prefs.getBoolean("codeMode", false);
        setup = parsePage(prefs.getString("setup", "HOME"), Page.HOME, true);
        fromReconnect = state != null && state.getBoolean("fromReconnect");
        if (state != null) codeMode = state.getBoolean("codeMode", codeMode);
        Intent launch = getIntent();
        boolean openAlerts = launch != null && OPEN_ALERTS.equals(launch.getAction());
        current = state == null ? (openAlerts ? Page.ALERTS : setup)
            : parsePage(state.getString("page"), setup, false);
        if (inSetup() && usb && (current == Page.SCAN || current == Page.RECONNECT))
            current = Page.HOME;
        launchedSettings = state != null && state.getBoolean("settings");
        boolean night = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
            == Configuration.UI_MODE_NIGHT_YES;
        canvas = getColor(R.color.canvas);
        surface = night ? 0xff191f26 : Color.WHITE;
        ink = night ? 0xfff5f9fb : 0xff112522;
        muted = night ? 0xffb3c1ca : 0xff526561;
        edge = night ? 0xff303943 : 0xffdfe9e6;
        accent = night ? 0xff74e7c8 : 0xff006b58;
        tint = night ? 0xff163931 : 0xffdff4ed;
        buttonInk = night ? 0xff082620 : Color.WHITE;

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(canvas);
        getWindow().setStatusBarColor(canvas);
        getWindow().setNavigationBarColor(surface);
        if (!night) getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener((v, insets) -> {
                android.graphics.Insets safe = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                root.setPadding(safe.left, safe.top, safe.right, 0);
                nav.setPadding(0, dp(3), 0, safe.bottom + dp(3));
                return insets;
            });
        }
        scroll = new ScrollView(this);
        scroll.setVerticalScrollBarEnabled(false);
        scroll.setOverScrollMode(View.OVER_SCROLL_NEVER);
        root.addView(scroll, new LinearLayout.LayoutParams(MATCH_PARENT, 0, 1));
        body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(body);
        scroll.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob) -> {
            int pad = Math.max(dp(21), (r - l - dp(520)) / 2);
            if (body.getPaddingLeft() != pad || body.getPaddingRight() != pad) {
                body.setPadding(pad, dp(12), pad, dp(22));
            }
        });
        View line = new View(this);
        line.setBackgroundColor(edge);
        root.addView(line, MATCH_PARENT, dp(1));
        nav = group(root, true, 0);
        nav.setBackgroundColor(surface);
        setContentView(root);
        if (Build.VERSION.SDK_INT >= 33) getOnBackInvokedDispatcher()
            .registerOnBackInvokedCallback(0, this::back);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null && OPEN_ALERTS.equals(intent.getAction())) {
            go(Page.ALERTS);
        }
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("page", current.name());
        state.putBoolean("settings", launchedSettings);
        state.putBoolean("fromReconnect", fromReconnect);
        state.putBoolean("codeMode", codeMode);
    }

    private boolean inSetup() { return current != Page.HELP && current != Page.ALERTS; }

    private void go(Page page) {
        if (page == Page.FINISH) fromReconnect = (current == Page.RECONNECT);
        else if (page != Page.HELP && page != Page.ALERTS) fromReconnect = false;
        current = page;
        if (inSetup()) {
            setup = page;
            SharedPreferences.Editor update = prefs.edit()
                .putString("setup", setup.name())
                .putBoolean("usb", usb)
                .putBoolean("codeMode", codeMode);
            if (page != Page.FINISH) update.remove("linkedAt");
            updatingPrefs = true;
            try { update.apply(); } finally { updatingPrefs = false; }
        }
        render();
    }

    private void setCodeMode(boolean useCode) {
        if (codeMode == useCode) return;
        codeMode = useCode;
        updatingPrefs = true;
        try { prefs.edit().putBoolean("codeMode", codeMode).apply(); } finally { updatingPrefs = false; }
        render();
    }

    private boolean enabled(String key) {
        // Some manufacturers hide these values. Only a positive reading can skip a step.
        try { return Settings.Global.getInt(getContentResolver(), key, 0) == 1; }
        catch (SecurityException ignored) { return false; }
    }

    private void begin(boolean cable) {
        usb = cable;
        codeMode = false;
        if (!usb && enabled("adb_wifi_enabled")) go(Page.SCAN);
        else go(enabled(Settings.Global.DEVELOPMENT_SETTINGS_ENABLED) ? Page.DEBUG : Page.DEVELOP);
    }

    private final SharedPreferences.OnSharedPreferenceChangeListener onLink = (store, key) -> {
        if (updatingPrefs) return;
        if ("setup".equals(key) || "linkedAt".equals(key) || "enabled".equals(key)) {
            runOnUiThread(() -> {
                if (isFinishing() || isDestroyed()) return;
                setup = parsePage(store.getString("setup", "HOME"), Page.HOME, true);
                if (inSetup()) current = setup;
                render();
            });
        }
    };

    private boolean isRecentlyLinked() {
        long linkedAt = prefs.getLong("linkedAt", 0);
        long elapsed = System.currentTimeMillis() - linkedAt;
        return linkedAt > 0 && elapsed >= 0 && elapsed < 120000;
    }

    private void disconnectPhone() {
        updatingPrefs = true;
        try {
            prefs.edit().putBoolean("enabled", false).remove("linkedAt")
                .putString("setup", "HOME").apply();
        } finally { updatingPrefs = false; }
        setup = Page.HOME;
        current = Page.HOME;
        Toast.makeText(this, "Disconnected and stopped sharing. Turn off Wireless debugging in Settings to end OS access.", Toast.LENGTH_LONG).show();
        render();
    }

    @Override protected void onPause() {
        prefs.unregisterOnSharedPreferenceChangeListener(onLink);
        super.onPause();
    }

    @Override protected void onResume() {
        super.onResume();
        prefs.registerOnSharedPreferenceChangeListener(onLink);
        setup = parsePage(prefs.getString("setup", "HOME"), Page.HOME, true);
        if (inSetup()) current = setup;
        boolean returned = launchedSettings;
        launchedSettings = false;
        if (returned && current == Page.DEVELOP && enabled(Settings.Global.DEVELOPMENT_SETTINGS_ENABLED))
            go(Page.DEBUG);
        else if (returned && current == Page.DEBUG && !usb && enabled("adb_wifi_enabled"))
            go(Page.SCAN);
        else render();
    }

    private void openWirelessDebugging() {
        launchedSettings = true;
        // Try vendor/system direct Wireless debugging action first, fall back to highlighted Developer options.
        Intent direct = new Intent("android.settings.WIRELESS_DEBUGGING_SETTINGS");
        if (direct.resolveActivity(getPackageManager()) != null) {
            try {
                startActivity(direct);
                return;
            } catch (ActivityNotFoundException | SecurityException ignored) { }
        }
        open(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS);
    }

    private void open(String action) {
        launchedSettings = true;
        // Settings can use this optional hint to scroll and highlight the target row.
        Intent settings = new Intent(action);
        if (Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS.equals(action)
                || Settings.ACTION_DEVICE_INFO_SETTINGS.equals(action)) {
            String key = Settings.ACTION_DEVICE_INFO_SETTINGS.equals(action)
                ? "build_number" : usb ? "enable_adb" : "toggle_adb_wireless";
            Bundle args = new Bundle();
            args.putString(":settings:fragment_args_key", key);
            settings.putExtra(":settings:show_fragment_args", args);
        }
        try { startActivity(settings); }
        catch (ActivityNotFoundException | SecurityException e) {
            try { startActivity(new Intent(Settings.ACTION_SETTINGS)); }
            catch (ActivityNotFoundException | SecurityException ignored) {
                launchedSettings = false;
                Toast.makeText(this, "Open Settings on your phone to follow these steps.", Toast.LENGTH_LONG).show();
            }
        }
    }

    @Override public void onBackPressed() { back(); }

    private void back() {
        switch (current) {
            case HOME: finish(); break;
            case HELP: case ALERTS: go(setup); break;
            case DEBUG:
                go(enabled(Settings.Global.DEVELOPMENT_SETTINGS_ENABLED) ? Page.HOME : Page.DEVELOP);
                break;
            case SCAN:
                go(enabled("adb_wifi_enabled") ? Page.HOME : Page.DEBUG);
                break;
            case FINISH:
                go(usb ? Page.DEBUG : (fromReconnect ? Page.RECONNECT : Page.SCAN));
                break;
            default: go(Page.HOME);
        }
    }

    private void render() {
        body.removeAllViews();
        nav.removeAllViews();
        LinearLayout head = group(body, true, 0);
        head.setMinimumHeight(dp(48));
        if (inSetup() && current != Page.HOME) {
            ImageView prev = icon(head, R.drawable.back, 48, ink);
            prev.setContentDescription("Back");
            clickable(prev, tint, 24, false, this::back);
            prev.setPadding(dp(13), dp(13), dp(13), dp(13));
            TextView heading = text(head, usb ? "USB setup" : "Wi-Fi setup", 17, ink, true, 0);
            heading.setPadding(dp(12), 0, 0, 0);
            head.addView(new Space(this), new LinearLayout.LayoutParams(0, 1, 1));
            TextView exit = text(head, "Close", 14, accent, true, 0);
            clickable(exit, Color.TRANSPARENT, 12, false, () -> go(Page.HOME));
            exit.setPadding(dp(10), dp(14), dp(10), dp(14));
        } else {
            icon(head, R.drawable.brand, 34, 0);
            text(head, "Conway", 23, ink, true, 0).setPadding(dp(10), 0, 0, 0);
        }
        switch (current) {
            case HOME: home(); break;
            case DEVELOP: develop(); break;
            case DEBUG: debugging(); break;
            case SCAN: pairStep(); break;
            case FINISH: finishGuide(); break;
            case RECONNECT: reconnect(); break;
            case ALERTS: alerts(); break;
            case HELP: help(); break;
        }
        tab(Page.HOME, R.drawable.computer, "Connect");
        tab(Page.ALERTS, R.drawable.bell, "Alerts");
        tab(Page.HELP, R.drawable.help, "Help");
        scroll.scrollTo(0, 0);
    }

    private void home() {
        LinearLayout hero = card(0xff112829);
        GradientDrawable sky = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
            new int[]{0xff12222a, 0xff0e403c});
        sky.setCornerRadius(dp(24));
        hero.setBackground(sky);
        ImageView art = new ImageView(this);
        art.setImageResource(R.drawable.landscape);
        hero.addView(art, params(MATCH_PARENT, dp(136), 0));
        text(hero, "Your phone on Linux", 25, Color.WHITE, true, 5);
        text(hero, "Mirror and control this phone with your laptop’s mouse and keyboard.", 15, 0xffc4dfda, false, 6);

        boolean sharing = Phone.enabled(this);
        boolean linked = isRecentlyLinked();
        if (linked || sharing) {
            LinearLayout activeCard = card(surface);
            text(activeCard, linked ? "Connected to laptop" : "Alert sharing is on", 16, accent, true, 0);
            text(activeCard,
                "Stop sharing alerts and reset Conway’s connection state, or open Settings to switch off debugging.",
                14, muted, false, 6);
            Button stopBtn = new Button(this);
            stopBtn.setAllCaps(false);
            stopBtn.setTypeface(Typeface.DEFAULT_BOLD);
            stopBtn.setTextSize(15);
            stopBtn.setText("Disconnect & stop sharing");
            stopBtn.setTextColor(accent);
            stopBtn.setStateListAnimator(null);
            stopBtn.setMinHeight(dp(46));
            clickable(stopBtn, tint, 13, false, this::disconnectPhone);
            stopBtn.setPadding(dp(12), dp(10), dp(12), dp(10));
            activeCard.addView(stopBtn, params(MATCH_PARENT, WRAP_CONTENT, 12));
        }

        text(body, "Connect your laptop", 20, ink, true, 22);
        if (WIFI_SUPPORTED) {
            boolean wifiReady = enabled("adb_wifi_enabled");
            option(R.drawable.wifi, "Pair via Wi-Fi",
                wifiReady ? "Wireless debugging is on  ·  Ready to pair" : "Scan the QR code in Conway on Linux",
                () -> begin(false));
        } else {
            text(body, "Wi-Fi pairing needs Android 11 or later. Use a USB data cable with this phone.", 15, muted, false, 8);
        }
        option(R.drawable.cable, "Use a USB cable", "Connect directly without Wi-Fi", () -> begin(true));
        if (WIFI_SUPPORTED) link("Already paired? Reconnect", () -> { usb = false; go(Page.RECONNECT); });
        LinearLayout note = group(body, true, 8);
        icon(note, R.drawable.shield, 18, muted);
        text(note, "Local connection  ·  No account needed", 13, muted, false, 0).setPadding(dp(8), 0, 0, 0);
    }

    private void progress(int step, int total) {
        LinearLayout bar = group(body, true, 18);
        for (int i = 1; i <= total; i++) {
            View part = new View(this);
            part.setBackground(shape(i <= step ? accent : edge, 4, false));
            LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(0, dp(5), 1);
            if (i > 1) p.leftMargin = dp(6);
            bar.addView(part, p);
        }
        text(body, "STEP " + step + " OF " + total, 12, accent, true, 14).setLetterSpacing(.09f);
    }

    /** Strictly non-clickable step-by-step path inside Android Settings. */
    private void settingsGuide(String heading, String[] steps, String footnote) {
        LinearLayout box = card(surface);
        text(box, heading, 13, accent, true, 0).setLetterSpacing(.06f);
        for (int i = 0; i < steps.length; i++) {
            LinearLayout row = group(box, true, i == 0 ? 12 : 10);
            TextView num = new TextView(this);
            num.setText(String.valueOf(i + 1));
            num.setTextSize(13);
            num.setTypeface(Typeface.DEFAULT_BOLD);
            num.setTextColor(accent);
            num.setGravity(Gravity.CENTER);
            num.setBackground(shape(tint, 13, false));
            row.addView(num, params(dp(26), dp(26), 0));
            TextView copy = text(row, steps[i], 15, ink, false, 0);
            copy.setLayoutParams(new LinearLayout.LayoutParams(0, WRAP_CONTENT, 1));
            copy.setPadding(dp(12), 0, 0, 0);
        }
        if (footnote != null) {
            text(box, footnote, 13, muted, false, 12);
        }
    }

    /** Compact two-option segmented toggle for QR code vs 6-digit pairing code. */
    private void modeSwitch() {
        LinearLayout pill = group(body, true, 16);
        pill.setBackground(shape(surface, 14, true));
        pill.setPadding(dp(4), dp(4), dp(4), dp(4));
        addSegment(pill, "QR code", !codeMode, () -> setCodeMode(false));
        addSegment(pill, "6-digit code", codeMode, () -> setCodeMode(true));
    }

    private void addSegment(LinearLayout parent, String label, boolean selected, Runnable click) {
        TextView btn = new TextView(this);
        btn.setText(label);
        btn.setTextSize(14);
        btn.setGravity(Gravity.CENTER);
        btn.setTypeface(selected ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        btn.setTextColor(selected ? buttonInk : muted);
        btn.setMinHeight(dp(40));
        btn.setPadding(dp(8), dp(8), dp(8), dp(8));
        clickable(btn, selected ? accent : Color.TRANSPARENT, 11, false, click);
        parent.addView(btn, new LinearLayout.LayoutParams(0, WRAP_CONTENT, 1));
    }

    private void develop() {
        progress(1, usb ? 3 : 4);
        title("Turn on Developer options", "Android hides pairing settings until you reveal them once.");
        settingsGuide(
            "IN ANDROID SETTINGS",
            new String[]{
                "Open About phone (on Samsung, open Software information next).",
                "Tap Build number 7 times and confirm your PIN if asked.",
                "Return to Conway when done."
            },
            null
        );
        action("Open About phone", true, () -> open(Settings.ACTION_DEVICE_INFO_SETTINGS));
        action("It’s on  ·  Next", false, () -> go(Page.DEBUG));
    }

    private void developerSettings() { open(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS); }

    private void debugging() {
        progress(2, usb ? 3 : 4);
        title(usb ? "Turn on USB debugging" : "Turn on Wireless debugging",
            usb ? "Connect your phone to your laptop with a USB data cable."
                : "Make sure both devices are on the same Wi-Fi network.");
        if (usb) {
            settingsGuide(
                "IN DEVELOPER OPTIONS",
                new String[]{
                    "Switch on USB debugging.",
                    "Plug in the USB cable and tap Allow on your phone."
                },
                "Only approve your own laptop."
            );
            action("Open Developer options", true, this::developerSettings);
            action("It’s on  ·  Next", false, () -> go(Page.FINISH));
        } else {
            settingsGuide(
                "IN DEVELOPER OPTIONS",
                new String[]{
                    "Switch on Wireless debugging and tap Allow.",
                    "Return here or tap the words “Wireless debugging” to pair right away."
                },
                "Only approve your own laptop on a trusted network."
            );
            action("Open Wireless debugging", true, this::openWirelessDebugging);
            action("It’s on  ·  Next", false, () -> go(Page.SCAN));
        }
    }

    private void pairStep() {
        progress(3, 4);
        title("Pair with your laptop",
            "Open Pair via Wi-Fi in Conway on your laptop, then pair using Android Settings.");
        modeSwitch();
        if (codeMode) {
            settingsGuide(
                "WHERE TO FIND THE CODE IN SETTINGS",
                new String[]{
                    "Tap the words “Wireless debugging” (not just the switch).",
                    "Tap “Pair device with pairing code”.",
                    "Keep that dialog open and enter the IP, port & 6 digits on your laptop."
                },
                "Android generates pairing codes inside Settings for security."
            );
        } else {
            settingsGuide(
                "WHERE TO SCAN IN SETTINGS",
                new String[]{
                    "Tap the words “Wireless debugging” (not just the switch).",
                    "Tap “Pair device with QR code” to open Android’s scanner.",
                    "Point at the QR code shown in Conway on your laptop."
                },
                "Android only allows pairing through its built-in scanner in Settings — the Camera app won’t work."
            );
        }
        action("Open Settings to pair", true, this::openWirelessDebugging);
        action("Done pairing  ·  Next", false, () -> go(Page.FINISH));
    }

    private void finishGuide() {
        progress(usb ? 3 : 4, usb ? 3 : 4);
        boolean seen = isRecentlyLinked();
        if (seen) {
            LinearLayout badge = group(body, true, 16);
            ImageView ok = icon(badge, R.drawable.check, 28, accent);
            ok.setBackground(shape(tint, 14, false));
            ok.setPadding(dp(5), dp(5), dp(5), dp(5));
            text(badge, "Connected", 15, accent, true, 0).setPadding(dp(10), 0, 0, 0);
        }
        title(seen ? "Your laptop found this phone" : "Check Conway on your laptop",
            "Select this phone under Devices and choose Mirror to start.");
        advice("Screen stays off while mirroring",
            "Conway darkens your phone display while you control it from Linux. Press Alt + Shift + O in the mirror window to light it up.");
        if (!seen) {
            advice("Phone not showing up?",
                usb ? "Unlock your phone, reconnect the cable, and tap Allow on the debugging prompt."
                    : "If your laptop is already listed under Paired devices, use Local address on Linux. Otherwise switch to 6-digit code.");
        }
        action("Done", true, () -> go(Page.HOME));
        if (seen) {
            action("Disconnect laptop", false, this::disconnectPhone);
        } else {
            if (usb) action("Review USB setup", false, () -> go(Page.DEBUG));
            else action("Try reconnecting", false, () -> go(Page.RECONNECT));
        }
    }

    private void reconnect() {
        title("Reconnect over Wi-Fi",
            "Join the same Wi-Fi, turn Wireless debugging back on, then click Refresh in Conway on Linux.");
        settingsGuide(
            "IF YOUR PHONE STAYS HIDDEN",
            new String[]{
                "Tap the words “Wireless debugging” inside Developer options.",
                "Copy the IP address & Port shown on that main screen.",
                "In Conway on Linux, click Local address and enter it."
            },
            "The pairing dialog uses a different port — use the main Wireless debugging screen."
        );
        action("Open Wireless debugging", true, this::openWirelessDebugging);
        action("Done  ·  Check laptop", false, () -> go(Page.FINISH));
    }

    private void advice(String heading, String detail) {
        LinearLayout box = card(surface);
        text(box, heading, 16, ink, true, 0);
        text(box, detail, 14, muted, false, 6);
    }

    private void alerts() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        boolean granted = Build.VERSION.SDK_INT >= 27
            ? (nm != null && nm.isNotificationListenerAccessGranted(new ComponentName(this, Alerts.class)))
            : Alerts.current != null;
        boolean sharing = Phone.enabled(this);
        title("Phone alerts", "Optional. Mirroring works without notification access.");
        advice(sharing && granted ? "Sharing is on" : sharing ? "Sharing paused" : "Sharing is off",
            "Conway can forward notifications and quick replies to your laptop while your phone is unlocked.");
        if (!granted || sharing) {
            action(sharing ? "Stop sharing" : "Allow notification access", true, () -> {
                if (sharing) setSharing(false);
                else open(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS);
            });
        } else {
            action("Enable sharing", true, () -> setSharing(true));
        }
        if (granted || sharing) link("Notification access settings", () -> open(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS));
    }

    private void setSharing(boolean enabled) {
        updatingPrefs = true;
        try { prefs.edit().putBoolean("enabled", enabled).apply(); } finally { updatingPrefs = false; }
        render();
    }

    private void help() {
        title("Connection help", "Tap Connect anytime to return where you left off.");
        if (WIFI_SUPPORTED) {
            option(R.drawable.scan, "Where is the QR scanner?", "How to open Android’s pairing scanner", () -> {
                usb = false;
                codeMode = false;
                go(Page.SCAN);
            });
            option(R.drawable.wifi, "Already paired?", "Reconnect a phone that isn’t showing up", () -> {
                usb = false;
                go(Page.RECONNECT);
            });
        }
        option(R.drawable.cable, "Use a USB cable", "Connect directly if Wi-Fi is restricted", () -> begin(true));
        advice("Phone screen went dark?",
            "Conway darkens your phone display while mirroring. Press Alt + Shift + O in the mirror window to turn it back on.");
        advice("End access",
            "Stop mirroring on your laptop. In Wireless debugging, tap your laptop under Paired devices and choose Forget.");
    }
}
