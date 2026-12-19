package io.conway.companion;

import android.service.notification.NotificationListenerService;

public class Alerts extends NotificationListenerService {
    static volatile Alerts current;
    @Override public void onListenerConnected() { current = this; }
    @Override public void onListenerDisconnected() { current = null; }
    @Override public void onDestroy() {
        if (current == this) current = null;
        super.onDestroy();
    }
}
