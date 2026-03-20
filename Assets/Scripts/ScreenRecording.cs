
using System;
using System.Collections;
using System.IO;
using System.Security.Cryptography;
using UnityEngine;
using UnityEngine.Android;
using UnityEngine.Networking;
using UnityEngine.UI;
using TMPro;
using PassthroughCameraSamples;

namespace ScreenRecording
{
    public class ScreenRecorder : MonoBehaviour
    {
        [SerializeField] private WebCamTextureManager webCamTextureManager;[SerializeField] private TMP_Text statusText;[SerializeField] private RawImage cameraImage;[SerializeField] private HandLogger handLogger;[SerializeField] private FileUploader uploader;[SerializeField] private FileDeleter deleter;[SerializeField] private Button recordButton;

        private WebCamTexture webCamTexture;
        private bool isRecording;
        private string outputFolder;
        private int frameCount;
        private Texture2D frameTexture;
        private Color32[] pixelBuffer;
        private float frameInterval;
        private float lastFrameTime; private bool isInitialized = false; // Flag to track initialization

        public float UploadTimer = 20f;
        private const long MaxStorageBytes = 1024L * 1024 * 1024; // 1GB

        private void Awake()
        {
            StartCoroutine(LoadConfigFromStreamingAssets());
            RequestPermissions();
            frameInterval = 1f / 15f; // Will be updated after config loads
            CleanupOldFailedUploads();
        }

        private void Start()
        {
            if (recordButton != null)
            {
                //recordButton.onClick.AddListener(ToggleRecording);
            }
            else
            {
                Debug.LogError("Record Button not assigned in Inspector.");
            }
            StartCoroutine(InitializeAfterConfig());
        }

        private IEnumerator InitializeAfterConfig()
        {
            yield return StartCoroutine(LoadConfigFromStreamingAssets());
            yield return StartCoroutine(InitializeCamera());
            isInitialized = true; // Mark initialization as complete
            StartCoroutine(AutomatedRecordingLoop()); // Start recording loop only after initialization
        }

        private IEnumerator AutomatedRecordingLoop()
        {
            while (isInitialized) // Only run if initialized
            {
                Debug.Log(">> Starting recording...");
                yield return StartCoroutine(StartRecording());
                Debug.Log(">> Stopping recording...");
                yield return new WaitForSeconds(10f); // Wait before next recording
            }
        }

        /*private void ToggleRecording()
        {
            if (!isRecording)
            {
                StartCoroutine(StartRecording());
                if (recordButton != null)
                    recordButton.GetComponentInChildren<TMP_Text>().text = "Stop Recording";
            }
            else
            {
                StopRecording();
                if (recordButton != null)
                    recordButton.GetComponentInChildren<TMP_Text>().text = "Start Recording";
            }
        }*/

        private void Update()
        {
            if (PassthroughCameraPermissions.HasCameraPermission.HasValue &&
                !PassthroughCameraPermissions.HasCameraPermission.Value && !isRecording)
            {
                if (statusText != null)
                    statusText.text = "No camera permission.";
            }
            else if (!isRecording && statusText != null && statusText.text.StartsWith("No camera"))
            {
                statusText.text = "Camera ready.";
            }
        }

        private void OnDestroy()
        {
            if (isRecording)
                StopRecording();
        }

        private IEnumerator LoadConfigFromStreamingAssets()
        {
            string filePath = Path.Combine(Application.streamingAssetsPath, "config.json");
            string jsonContent = "";
            Debug.Log("Config.json File path +++++++++++++++++++++ " + filePath);

            if (Application.platform == RuntimePlatform.Android)
            {
                using (UnityWebRequest www = UnityWebRequest.Get(filePath))
                {
                    yield return www.SendWebRequest();
                    if (www.result != UnityWebRequest.Result.Success)
                    {
                        Debug.LogError($"Failed to load config.json: {www.error}");
                        yield break;
                    }
                    jsonContent = www.downloadHandler.text;
                    Debug.LogWarning("config Content::::::::" + jsonContent);
                }
            }
            else
            {
                try
                {
                    jsonContent = File.ReadAllText(filePath);
                }
                catch (Exception e)
                {
                    Debug.LogError($"Failed to read config: {e.Message}");
                    yield break;
                }
            }

            try
            {
                ConfigData config = JsonUtility.FromJson<ConfigData>(jsonContent);
                UploadTimer = config.settings.uploadTimer;
                frameInterval = 1f / config.settings.targetFPS;
                if (uploader != null)
                {
                    uploader.serverUrl = config.settings.serverUrl;
                    uploader.apiKey = config.apiKey;
                    uploader.maxRetries = config.settings.maxRetries;
                }
            }
            catch (Exception e)
            {
                Debug.LogError($"Failed to parse config: {e.Message}");
            }
        }

        private IEnumerator InitializeCamera()
        {
            if (webCamTextureManager == null || statusText == null)
            {
                Debug.LogError("Required components (WebCamTextureManager or statusText) not assigned in Inspector.");
                yield break;
            }

            while (!PassthroughCameraPermissions.HasCameraPermission.HasValue ||
                   !PassthroughCameraPermissions.HasCameraPermission.Value)
            {
                statusText.text = "Waiting for camera permission...";
                yield return null;
            }

            while (webCamTextureManager.WebCamTexture == null)
            {
                yield return null;
            }

            webCamTexture = webCamTextureManager.WebCamTexture;
            if (cameraImage != null)
                cameraImage.texture = webCamTexture;
            statusText.text = "Camera ready.";
        }

        private IEnumerator StartRecording()
        {
            if (!PassthroughCameraPermissions.HasCameraPermission.HasValue ||
                !PassthroughCameraPermissions.HasCameraPermission.Value)
            {
                statusText.text = "Camera permission denied.";
                yield break;
            }

            if (!Permission.HasUserAuthorizedPermission(Permission.ExternalStorageWrite))
            {
                statusText.text = "Storage permission denied.";
                yield break;
            }

            if (!webCamTexture.isPlaying)
            {
                webCamTexture.Play();
                yield return new WaitUntil(() => webCamTexture.isPlaying);
            }

            outputFolder = $"{Application.persistentDataPath}/ScreenRecording_{DateTime.Now:yyyyMMdd_HHmmss}";
            try
            {
                Directory.CreateDirectory(outputFolder);
            }
            catch (Exception e)
            {
                statusText.text = $"Error creating folder: {e.Message}";
                yield break;
            }

            handLogger?.StartLogging(outputFolder);

            int width = Mathf.RoundToInt(webCamTexture.width * 0.5f);
            int height = Mathf.RoundToInt(webCamTexture.height * 0.5f);
            frameTexture = new Texture2D(width, height, TextureFormat.RGBA32, false);
            pixelBuffer = new Color32[width * height];
            frameCount = 0;
            lastFrameTime = Time.time;
            isRecording = true;
            statusText.text = "Recording frames...";

            float startTime = Time.time;
            float duration = Mathf.Max(UploadTimer, 5f);
            while (isRecording && Time.time - startTime < duration)
            {
                if (Time.time - lastFrameTime >= frameInterval)
                {
                    try
                    {
                        CaptureFrame(width, height);
                        statusText.text = $"Recording frames... ({frameCount} saved)";
                    }
                    catch (Exception e)
                    {
                        statusText.text = $"Error capturing frame: {e.Message}";
                        isRecording = false;
                        yield break;
                    }
                    lastFrameTime = Time.time;
                }
                yield return null;
            }

            if (isRecording)
                StopRecording();
        }

        private void CaptureFrame(int width, int height)
        {
            Texture2D temp = new Texture2D(webCamTexture.width, webCamTexture.height, TextureFormat.RGBA32, false);
            temp.SetPixels32(webCamTexture.GetPixels32());
            temp.Apply();

            Texture2D scaled = ScaleTexture(temp, width, height);
            frameTexture.SetPixels32(scaled.GetPixels32());
            frameTexture.Apply();

            string filePath = $"{outputFolder}/frame_{frameCount:D06}.png";
            File.WriteAllBytes(filePath, frameTexture.EncodeToPNG());
            frameCount++;

            Destroy(temp);
            Destroy(scaled);
        }

        private void StopRecording()
        {
            Debug.Log($"[StopRecording] Called at: {DateTime.Now}, frames captured: {frameCount}");
            if (!isRecording) return;

            isRecording = false;
            handLogger?.StopLogging();
            if (frameTexture != null) Destroy(frameTexture);
            frameTexture = null;
            pixelBuffer = null;

            string zipFileName = Path.GetFileName(outputFolder) + ".zip";
            string zipPath = ZipUtility.ZipFolder(outputFolder, zipFileName);
            if (zipPath != null)
            {
                string fileHash = ComputeFileHash(zipPath);
                if (uploader != null)
                {
                    uploader.AddToUploadQueue(zipPath, fileHash);
                    statusText.text = $"Recording stopped. {frameCount} frames saved. Queued for upload.";
                }
                else
                {
                    statusText.text = $"Recording stopped. {frameCount} frames saved. Failed to queue upload (Uploader missing).";
                }
                if (deleter != null)
                {
                    //deleter.AddToDeleteQueue(zipPath, outputFolder);
                }
                else
                {
                    statusText.text += "\nFailed to queue deletion (Deleter missing).";
                }
            }
            else
            {
                statusText.text = $"Recording stopped. {frameCount} frames saved. Failed to create ZIP file.";
            }
        }

        private void RequestPermissions()
        {
            if (!Permission.HasUserAuthorizedPermission(Permission.Camera))
                Permission.RequestUserPermission(Permission.Camera);
            if (!Permission.HasUserAuthorizedPermission(Permission.ExternalStorageWrite))
                Permission.RequestUserPermission(Permission.ExternalStorageWrite);
            if (!Permission.HasUserAuthorizedPermission(Permission.ExternalStorageRead))
                Permission.RequestUserPermission(Permission.ExternalStorageRead);
        }

        private void CleanupOldFailedUploads()
        {
            string failedDir = Path.Combine(Application.persistentDataPath, "failed_uploads");
            if (!Directory.Exists(failedDir)) return;

            try
            {
                long totalSize = 0;
                foreach (string file in Directory.GetFiles(failedDir, "*.zip"))
                {
                    FileInfo info = new FileInfo(file);
                    totalSize += info.Length;
                    if (DateTime.Now.Subtract(info.LastWriteTime).TotalDays > 7)
                    {
                        try { File.Delete(file); } catch { }
                    }
                }
                if (totalSize > MaxStorageBytes)
                {
                    Debug.LogWarning($"Failed uploads size ({totalSize / (1024 * 1024)} MB) exceeds limit ({MaxStorageBytes / (1024 * 1024)} MB).");
                }
            }
            catch (Exception e)
            {
                Debug.LogError($"Cleanup failed: {e.Message}");
            }
        }

        private string ComputeFileHash(string filePath)
        {
            try
            {
                using (var sha256 = SHA256.Create())
                using (var stream = File.OpenRead(filePath))
                {
                    byte[] hash = sha256.ComputeHash(stream);
                    return BitConverter.ToString(hash).Replace("-", "").ToLower();
                }
            }
            catch (Exception e)
            {
                Debug.LogError($"Failed to compute hash for {filePath}: {e.Message}");
                return Path.GetFileName(filePath);
            }
        }

        private Texture2D ScaleTexture(Texture2D source, int width, int height)
        {
            RenderTexture rt = RenderTexture.GetTemporary(width, height, 0, RenderTextureFormat.ARGB32);
            RenderTexture.active = rt;
            Graphics.Blit(source, rt);
            Texture2D result = new Texture2D(width, height, TextureFormat.RGBA32, false);
            result.ReadPixels(new Rect(0, 0, width, height), 0, 0);
            result.Apply();
            RenderTexture.ReleaseTemporary(rt);
            return result;
        }

        [Serializable]
        private struct ConfigData
        {
            public string version;
            public string apiKey;
            public string updateCheckUrl;
            public string lastModified;
            public bool debugMode;
            public string[] supportedPlatforms;
            public ConfigSettings settings;
        }

        [Serializable]
        private struct ConfigSettings
        {
            public float resolutionScale;
            public int targetFPS;
            public float uploadTimer;
            public string serverUrl;
            public int maxRetries;
            public float retryBaseIntervalSeconds;
            public long maxStorageBytes;
        }
    }

}