package xyz.aethersx2.android;

import android.app.Activity;
import android.app.Application;
import android.content.Context;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Log;

import com.discord.socialsdk.DiscordSocialSdkInit;

import java.util.Objects;

/**
 * Shows the running game as the user's Discord activity, through the Discord app on the device.
 * Compiled and injected by patches/patch_discord_rpc.py, which also adds the two calls into it.
 *
 * Everything here is best-effort: any failure is logged and the emulator carries on. All state
 * and every SDK call lives on one background thread, so nothing needs locking or blocks the game.
 */
public final class DiscordPresence implements Application.ActivityLifecycleCallbacks {
    private static final String TAG = "DiscordRPC";
    private static final String PREF_KEY = "UI/DiscordRichPresence";
    private static final String COVER_URL =
            "https://raw.githubusercontent.com/xlenore/ps2-covers/main/covers/default/%s.jpg";
    private static final long PUMP_INTERVAL_MS = 250;
    private static final long RETRY_DELAY_MS = 5000;

    private static DiscordPresence sInstance;

    private final Context mContext;
    private final Handler mHandler;

    // Main thread only.
    private Activity mActivity;

    // Handler thread only.
    private boolean mVisible;
    private String mPath;
    private String mSerial;
    private String mTitle;
    private long mStartedAt;
    private boolean mAttached;
    private boolean mBroken;
    private boolean mRunning;
    private boolean mPublished;

    private final Runnable mPump = new Runnable() {
        @Override
        public void run() {
            nativeRunCallbacks();
            mHandler.postDelayed(this, PUMP_INTERVAL_MS);
        }
    };

    // Discord's service is often still waking up on the first attempt, so try once more.
    private final Runnable mRetry = () -> {
        if (mPublished && nativeLastUpdateFailed()) {
            Log.i(TAG, "Retrying presence update");
            publish();
        }
    };

    private DiscordPresence(Context context) {
        mContext = context;
        HandlerThread thread = new HandlerThread("discord-rpc");
        thread.start();
        mHandler = new Handler(thread.getLooper());
    }

    /** Called from EmulationActivity.onCreate(). */
    public static synchronized void attach(Activity activity) {
        if (sInstance == null) {
            Application app = activity.getApplication();
            sInstance = new DiscordPresence(app);
            app.registerActivityLifecycleCallbacks(sInstance);
        }
        sInstance.mActivity = activity;
    }

    /** Called from NativeLibrary.onGameChanged(), on the emulation thread. */
    public static synchronized void onGameChanged(String path, String serial, String title) {
        DiscordPresence self = sInstance;
        if (self != null) {
            self.mHandler.post(() -> self.setGame(path, serial, title));
        }
    }

    private void setGame(String path, String serial, String title) {
        if (Objects.equals(path, mPath) && Objects.equals(serial, mSerial)
                && Objects.equals(title, mTitle)) {
            return;
        }
        if (!Objects.equals(path, mPath)) {
            mStartedAt = System.currentTimeMillis();
        }
        mPath = path;
        mSerial = serial;
        mTitle = title;
        clear();
        refresh();
    }

    private boolean isEnabled() {
        return mContext.getSharedPreferences(mContext.getPackageName() + "_preferences",
                Context.MODE_PRIVATE).getBoolean(PREF_KEY, false);
    }

    /**
     * Opening the settings stops EmulationActivity and closing them starts it again, so reading
     * the toggle here is enough for it to apply to a game that is already running.
     *
     * A game is first reported without a title, before its disc has been identified. Nothing is
     * published until the title arrives.
     */
    private void refresh() {
        if (!mVisible || isEmpty(mTitle)) {
            clear();
        } else if (!isEnabled()) {
            stop();
        } else if (!mPublished && start()) {
            mPublished = true;
            publish();
            mHandler.removeCallbacks(mRetry);
            mHandler.postDelayed(mRetry, RETRY_DELAY_MS);
        }
    }

    private void publish() {
        String cover = isEmpty(mSerial) ? null : String.format(COVER_URL, mSerial);
        Log.i(TAG, "Publishing presence for '" + mTitle + "'");
        nativeUpdate(mTitle, cover, mStartedAt);
    }

    private void clear() {
        if (mPublished) {
            mPublished = false;
            nativeClear();
        }
    }

    /** The SDK is only loaded here, so it never runs for anyone who leaves the toggle off. */
    private boolean start() {
        if (mRunning) return true;
        if (mBroken) return false;
        try {
            if (!mAttached) {
                DiscordSocialSdkInit.setEngineActivity(new EngineActivity(mContext));
                System.loadLibrary("discordpresence");
                mAttached = true;
            }
            nativeStart();
        } catch (Throwable t) {
            Log.e(TAG, "Discord SDK failed to start", t);
            mBroken = true;
            return false;
        }
        mRunning = true;
        mHandler.post(mPump);
        return true;
    }

    private void stop() {
        if (!mRunning) return;
        mRunning = false;
        mPublished = false;
        mHandler.removeCallbacks(mPump);
        nativeStop();
    }

    private static boolean isEmpty(String s) {
        return s == null || s.isEmpty();
    }

    @Override
    public void onActivityStarted(Activity activity) {
        if (activity == mActivity) mHandler.post(() -> { mVisible = true; refresh(); });
    }

    @Override
    public void onActivityStopped(Activity activity) {
        if (activity == mActivity) mHandler.post(() -> { mVisible = false; refresh(); });
    }

    @Override
    public void onActivityDestroyed(Activity activity) {
        if (activity != mActivity) return;
        mActivity = null;
        mHandler.post(() -> { mPath = mSerial = mTitle = null; stop(); });
    }

    @Override public void onActivityCreated(Activity activity, Bundle state) {}
    @Override public void onActivityResumed(Activity activity) {}
    @Override public void onActivityPaused(Activity activity) {}
    @Override public void onActivitySaveInstanceState(Activity activity, Bundle state) {}

    private static native void nativeStart();
    private static native void nativeUpdate(String name, String imageUrl, long startedAtMs);
    private static native boolean nativeLastUpdateFailed();
    private static native void nativeClear();
    private static native void nativeRunCallbacks();
    private static native void nativeStop();

    /**
     * The SDK keeps the Activity it is given in a static field and binds Discord's service from
     * it. Handing it this wrapper around the application context, instead of EmulationActivity,
     * avoids leaking that activity and losing the binding when it is destroyed.
     */
    private static final class EngineActivity extends Activity {
        EngineActivity(Context context) {
            attachBaseContext(context);
        }
    }
}
