package io.conway.companion;

import android.app.*;
import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.os.*;
import android.service.notification.StatusBarNotification;
import android.util.Base64;
import org.json.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.regex.Pattern;

public class Phone extends ContentProvider {
    private static final Pattern CALL_ACTION =
        Pattern.compile("answer|accept|decline|reject|hang up|end call");
    public boolean onCreate(){ return true; }
    public String getType(Uri uri){ return null; }
    public Cursor query(Uri u,String[] p,String s,String[] a,String o){ throw new UnsupportedOperationException(); }
    public Uri insert(Uri u,ContentValues v){ throw new UnsupportedOperationException(); }
    public int delete(Uri u,String s,String[] a){ throw new UnsupportedOperationException(); }
    public int update(Uri u,ContentValues v,String s,String[] a){ throw new UnsupportedOperationException(); }

    static boolean enabled(Context context) {
        return context.getSharedPreferences("conway",0).getBoolean("enabled",false);
    }
    static String clip(CharSequence text, int n) {
        return text==null ? "" : text.subSequence(0,Math.min(n,text.length())).toString();
    }
    static String id(MessageDigest sha, StatusBarNotification item) {
        sha.reset();
        byte[] hash=sha.digest(
            (item.getKey()+"#"+item.getPostTime()).getBytes(StandardCharsets.UTF_8));
        return Base64.encodeToString(hash,Base64.URL_SAFE|Base64.NO_WRAP|Base64.NO_PADDING);
    }
    static RemoteInput input(Notification.Action a) {
        if(a.getRemoteInputs()!=null)
            for(RemoteInput r:a.getRemoteInputs()) if(r.getAllowFreeFormInput()) return r;
        return null;
    }

    JSONObject handle(String method, JSONObject req) throws Exception {
        JSONObject result=new JSONObject();
        Context ctx=getContext();
        if(ctx==null) return result.put("state","Waiting for Android.");
        Alerts service=Alerts.current;
        if(!enabled(ctx)) return result.put("state","Sharing is off on your phone.");
        if(service==null) return result.put("state","Allow notification access on your phone.");
        KeyguardManager km=ctx.getSystemService(KeyguardManager.class);
        if(km==null || km.isDeviceLocked())
            return result.put("state","Unlock your phone to view alerts.");
        JSONArray list=new JSONArray();
        StatusBarNotification[] active=service.getActiveNotifications();
        if(active==null) return result.put("state","Waiting for Android.");
        MessageDigest sha=MessageDigest.getInstance("SHA-256");
        boolean isAction="action".equals(method);
        String targetId=isAction ? req.optString("id") : null;
        int targetIndex=isAction ? req.optInt("index",-1) : -1;
        for(StatusBarNotification s:active) {
            if(!isAction && list.length()>=45) break;
            Notification n=s.getNotification();
            if(n==null || n.visibility==Notification.VISIBILITY_SECRET || (n.flags & Notification.FLAG_GROUP_SUMMARY)!=0) continue;
            String key=id(sha,s);
            if(isAction && !key.equals(targetId)) continue;
            boolean call=Notification.CATEGORY_CALL.equals(n.category);
            if(isAction) {
                if(n.actions!=null && targetIndex>=0 && targetIndex<n.actions.length) {
                    Notification.Action action=n.actions[targetIndex];
                    if(action!=null && action.actionIntent!=null && !(Build.VERSION.SDK_INT>=31 && action.isAuthenticationRequired())) {
                        RemoteInput reply=input(action);
                        String title=clip(action.title,40);
                        if(reply!=null || (call && CALL_ACTION.matcher(title.trim().toLowerCase(Locale.ROOT)).matches())) {
                            Intent intent=new Intent();
                            if(reply!=null){
                                String message=req.optString("message","").trim();
                                if(message.isEmpty() || message.length()>2000) return result.put("error","Check the reply length.");
                                Bundle data=new Bundle();
                                data.putCharSequence(reply.getResultKey(),message);
                                RemoteInput.addResultsToIntent(new RemoteInput[]{reply},intent,data);
                            }
                            action.actionIntent.send(ctx,0,intent);
                            return result.put("ok",true);
                        }
                    }
                }
                return result.put("error","This notification changed. Refresh and try again.");
            }
            Bundle extras=n.extras;
            String titleText=clip(extras!=null ? extras.getCharSequence(Notification.EXTRA_TITLE) : null,120);
            String bodyText=clip(extras!=null ? extras.getCharSequence(Notification.EXTRA_TEXT) : null,350);
            if(!call && titleText.isEmpty() && bodyText.isEmpty()) continue;
            JSONArray actions=new JSONArray();
            if(n.actions!=null) for(int i=0;i<n.actions.length;i++){
                Notification.Action action=n.actions[i];
                if(action==null || action.actionIntent==null) continue;
                RemoteInput reply=input(action);
                String title=clip(action.title,40);
                if(reply==null && !(call && CALL_ACTION.matcher(title.trim().toLowerCase(Locale.ROOT)).matches())) continue;
                if(Build.VERSION.SDK_INT>=31 && action.isAuthenticationRequired()) continue;
                actions.put(new JSONObject().put("index",i).put("reply",reply!=null).put("title",title));
            }
            list.put(new JSONObject().put("id",key).put("time",s.getPostTime()).put("call",call)
                .put("app",s.getPackageName()).put("title",titleText).put("text",bodyText).put("actions",actions));
        }
        if(isAction) return result.put("error","This notification changed. Refresh and try again.");
        return result.put("state","Ready").put("items",list);
    }

    @Override public Bundle call(String method,String arg,Bundle extras) {
        if(Binder.getCallingUid()!=2000) throw new SecurityException("Android shell only");
        long identity=Binder.clearCallingIdentity();
        try {
            // Setup works without notification access. Never start an activity or enable sharing.
            if ("linked".equals(method)) {
                Context ctx = getContext();
                if (ctx != null && ("USB".equals(arg) || "Wireless".equals(arg))) {
                    SharedPreferences prefs = ctx.getSharedPreferences("conway", Context.MODE_PRIVATE);
                    String step = prefs.getString("setup", "HOME");
                    if ("HOME".equals(step)) {
                        prefs.edit().putLong("linkedAt", System.currentTimeMillis()).apply();
                    } else if (prefs.getBoolean("usb", false) == "USB".equals(arg)
                            && ("DEBUG".equals(step) || "SCAN".equals(step)
                                || "CODE".equals(step) || "RECONNECT".equals(step)
                                || "FINISH".equals(step))) {
                        prefs.edit().putLong("linkedAt", System.currentTimeMillis())
                            .putString("setup", "FINISH").apply();
                    }
                }
                return Bundle.EMPTY;
            }
            if ("unlinked".equals(method)) {
                Context ctx = getContext();
                if (ctx != null) {
                    SharedPreferences prefs = ctx.getSharedPreferences("conway", Context.MODE_PRIVATE);
                    prefs.edit().putBoolean("enabled", false).remove("linkedAt")
                        .putString("setup", "HOME").apply();
                }
                return Bundle.EMPTY;
            }
            String payload;
            try {
                JSONObject req=arg==null ? new JSONObject() :
                    new JSONObject(new String(Base64.decode(arg,Base64.URL_SAFE),StandardCharsets.UTF_8));
                payload=handle(method,req).toString();
            } catch (Exception e) { payload="{\"error\":\"Android could not complete this request.\"}"; }
            Bundle out=new Bundle();
            out.putString("result", Base64.encodeToString(payload.getBytes(StandardCharsets.UTF_8),Base64.NO_WRAP));
            return out;
        } finally { Binder.restoreCallingIdentity(identity); }
    }
}
