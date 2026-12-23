// JNI bridge from DiscordPresence.java to the Discord Social SDK.
//
// Only the SDK's unauthenticated RPC path is used: set an application ID and update or clear the
// presence, never Client::Connect. The SDK passes that to the signed-in Discord app on the device,
// so there is no login. Every function is called from DiscordPresence's one background thread.

#include <jni.h>
#include <android/log.h>

#include <chrono>
#include <memory>
#include <string>
#include <thread>

#define DISCORDPP_IMPLEMENTATION
#include "discordpp.h"

#ifndef DISCORD_APP_ID
#error "DISCORD_APP_ID must be defined"
#endif

#define JNI_FN(ret, name) \
    extern "C" JNIEXPORT ret JNICALL Java_xyz_aethersx2_android_DiscordPresence_##name

namespace {
std::unique_ptr<discordpp::Client> gClient;
bool gLastUpdateFailed = false;

std::string ToString(JNIEnv *env, jstring value) {
    if (value == nullptr) return {};
    const char *chars = env->GetStringUTFChars(value, nullptr);
    if (chars == nullptr) return {};
    std::string result(chars);
    env->ReleaseStringUTFChars(value, chars);
    return result;
}
}  // namespace

JNI_FN(void, nativeStart)(JNIEnv *, jclass) {
    gClient = std::make_unique<discordpp::Client>();
    gClient->SetApplicationId(DISCORD_APP_ID);
}

JNI_FN(void, nativeUpdate)(JNIEnv *env, jclass, jstring name, jstring imageUrl, jlong startedAtMs) {
    if (!gClient) return;
    const std::string title = ToString(env, name);
    const std::string image = ToString(env, imageUrl);

    discordpp::Activity activity;
    activity.SetType(discordpp::ActivityTypes::Playing);
    activity.SetName(title);

    discordpp::ActivityTimestamps timestamps;
    timestamps.SetStart(static_cast<uint64_t>(startedAtMs));
    activity.SetTimestamps(timestamps);

    if (!image.empty()) {
        discordpp::ActivityAssets assets;
        assets.SetLargeImage(image);
        assets.SetLargeText(title);
        activity.SetAssets(assets);
    }

    gLastUpdateFailed = false;
    gClient->UpdateRichPresence(activity, [](const discordpp::ClientResult &result) {
        gLastUpdateFailed = !result.Successful();
        __android_log_print(gLastUpdateFailed ? ANDROID_LOG_WARN : ANDROID_LOG_INFO, "DiscordRPC",
                            "Presence update %s: %s", gLastUpdateFailed ? "rejected" : "accepted",
                            result.ToString().c_str());
    });
}

JNI_FN(jboolean, nativeLastUpdateFailed)(JNIEnv *, jclass) {
    return gLastUpdateFailed ? JNI_TRUE : JNI_FALSE;
}

JNI_FN(void, nativeClear)(JNIEnv *, jclass) {
    if (gClient) gClient->ClearRichPresence();
}

JNI_FN(void, nativeRunCallbacks)(JNIEnv *, jclass) {
    discordpp::RunCallbacks();
}

JNI_FN(void, nativeStop)(JNIEnv *, jclass) {
    if (!gClient) return;
    gClient->ClearRichPresence();
    // Give the clear a moment to reach Discord before the connection goes away.
    for (int i = 0; i < 5; ++i) {
        discordpp::RunCallbacks();
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    gClient.reset();
}
