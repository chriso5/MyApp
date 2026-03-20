using UnityEngine;
using TMPro;

public class BatteryAndStorageDisplay : MonoBehaviour
{
    public TMP_Text batteryText;
    public TMP_Text storageText;

    void Update()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        // Battery percentage
        using (AndroidJavaClass unityPlayer = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
        {
            AndroidJavaObject activity = unityPlayer.GetStatic<AndroidJavaObject>("currentActivity");
            AndroidJavaObject intentFilter = new AndroidJavaObject("android.content.IntentFilter", "android.intent.action.BATTERY_CHANGED");
            AndroidJavaObject batteryIntent = activity.Call<AndroidJavaObject>("registerReceiver", null, intentFilter);

            int level = batteryIntent.Call<int>("getIntExtra", "level", -1);
            int scale = batteryIntent.Call<int>("getIntExtra", "scale", -1);
            float batteryPct = (level * 100f) / scale;

            if (batteryText != null)
                batteryText.text = $" Battery: {batteryPct:F0}%";
        }

        // Free storage
        using (AndroidJavaObject statFs = new AndroidJavaObject("android.os.StatFs", Application.persistentDataPath))
        {
            long blockSize = statFs.Call<long>("getBlockSizeLong");
            long availableBlocks = statFs.Call<long>("getAvailableBlocksLong");
            float availableMB = (blockSize * availableBlocks) / (1024f * 1024f);

            if (storageText != null)
                storageText.text = $"Free Space: {availableMB:F0} MB";
        }
#else
        // Simulated values in editor
        if (batteryText != null)
            batteryText.text = "Battery: 100% (Simulated)";
        if (storageText != null)
            storageText.text = "Free Space: 9999 MB (Simulated)";
#endif
    }
}
