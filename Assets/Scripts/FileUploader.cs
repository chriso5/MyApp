using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using UnityEngine;
using UnityEngine.Networking;

public class FileUploader : MonoBehaviour
{
    public string serverUrl { get; set; } = "http://34.90.108.249:3000/upload"; public string apiKey { get; set; } = "test123"; public int maxRetries { get; set; } = 3;

    private string uploadQueuePath;
    private bool isProcessingQueue = false;
    private readonly object queueLock = new object();

    [System.Serializable]
    private struct UploadQueueData
    {
        public UploadItem[] queue;
        public string version;
    }

    [System.Serializable]
    private struct UploadItem
    {
        public string filePath;
        public string fileHash;
        public int retryCount;
    }

    private void Awake()
    {
        uploadQueuePath = Path.Combine(Application.persistentDataPath, "uploadQueue.json");
    }

    void Start()
    {
        LoadUploadQueue();
        StartCoroutine(ProcessUploadQueueLoop());
    }

    private void LoadUploadQueue()
    {
        if (File.Exists(uploadQueuePath))
        {
            try
            {
                string jsonContent = File.ReadAllText(uploadQueuePath);
                JsonUtility.FromJson<UploadQueueData>(jsonContent);
            }
            catch (Exception e)
            {
                Debug.LogError($"Failed to load upload queue: {e.Message}");
            }
        }
    }

    private void SaveUploadQueue(UploadQueueData data)
    {
        try
        {
            string jsonContent = JsonUtility.ToJson(data, true);
            lock (queueLock)
            {
                File.WriteAllText(uploadQueuePath, jsonContent);
            }
        }
        catch (Exception e)
        {
            Debug.LogError($"Failed to save upload queue: {e.Message}");
        }
    }

    public IEnumerator ProcessUploadQueueLoop()
    {
        while (true)
        {
            if (!isProcessingQueue)
            {
                yield return StartCoroutine(ProcessUploadQueue());
            }
            yield return new WaitForSeconds(30f);
        }
    }

    private IEnumerator ProcessUploadQueue()
    {
        isProcessingQueue = true;
        UploadQueueData queueData = LoadQueueFromFile();

        if (queueData.queue == null || queueData.queue.Length == 0)
        {
            isProcessingQueue = false;
            yield break;
        }

        foreach (var item in queueData.queue.ToList())
        {
            bool wasSuccessful = false;
            yield return StartCoroutine(UploadFile(item.filePath, item.fileHash, item.retryCount, success => wasSuccessful = success));

            if (wasSuccessful)
            {
                RemoveFromUploadQueue(item.fileHash);
            }
        }

        isProcessingQueue = false;
    }

    private IEnumerator UploadFile(string filePath, string fileHash, int retryCount, Action<bool> onComplete)
    {
        if (!File.Exists(filePath))
        {
            Debug.LogWarning($"UploadFile: File not found: {filePath}");
            onComplete?.Invoke(false);
            yield break;
        }

        byte[] fileData;
        try
        {
            fileData = File.ReadAllBytes(filePath);
        }
        catch (Exception e)
        {
            Debug.LogError($"UploadFile: Failed to read file: {e.Message}");
            onComplete?.Invoke(false);
            yield break;
        }

        WWWForm form = new WWWForm();
        form.AddBinaryData("file", fileData, Path.GetFileName(filePath), "application/zip");
        FieldInfo fieldInfo = typeof(WWWForm).GetField("headers", BindingFlags.NonPublic | BindingFlags.Instance);
        var headers = fieldInfo?.GetValue(form) as Hashtable;

        Debug.LogError("Form Headers:");
        if (headers != null)
        {
            foreach (DictionaryEntry entry in headers)
            {
                Debug.LogError($"{entry.Key}: {entry.Value}");
            }
        }


        int attempts = retryCount;
        bool isUploadSuccess = false;

        while (attempts < maxRetries && !isUploadSuccess)
        {
            attempts++;
            Debug.Log($"UploadFile: Attempt {attempts}/{maxRetries} - Uploading {filePath}");

            string url = serverUrl + "?filename=" + UnityWebRequest.EscapeURL(Path.GetFileName(filePath));
            Debug.LogError(url);
            using (UnityWebRequest www = UnityWebRequest.Post(url, form))
            {
                www.timeout = Mathf.Clamp(Mathf.CeilToInt(fileData.Length / (1024f * 1024f) * 10f), 20, 120);
                www.SetRequestHeader("x-api-key", apiKey);

                yield return www.SendWebRequest();

                Debug.Log($"UploadFile: HTTP Status Code: {www.responseCode}");

                if (www.result == UnityWebRequest.Result.Success && www.responseCode == 200)
                {
                    Debug.Log($"UploadFile: Upload successful: {filePath}");
                    FileDeleter.Instance?.AddToDeleteQueue(filePath, Path.Combine(
                        Path.GetDirectoryName(filePath),
                        Path.GetFileNameWithoutExtension(filePath)
                    ));
                    onComplete?.Invoke(true);
                    yield break;
                }
                else
                {
                    Debug.LogError($"UploadFile: Upload failed - {www.error} | Response Code: {www.responseCode} | Body: {www.downloadHandler.text}");

                    if (attempts < maxRetries)
                    {
                        float waitTime = Mathf.Pow(2, attempts);
                        Debug.Log($"UploadFile: Retrying in {waitTime} seconds...");
                        yield return new WaitForSeconds(waitTime);
                    }
                }
            }
        }

        if (!isUploadSuccess)
        {
            Debug.LogError($"UploadFile: Max retries reached for {filePath}");

            string failedDir = Path.Combine(Application.persistentDataPath, "failed_uploads");
            try
            {
                if (!Directory.Exists(failedDir))
                {
                    Directory.CreateDirectory(failedDir);
                }

                string destPath = Path.Combine(failedDir, Path.GetFileName(filePath));
                File.Move(filePath, destPath);
                Debug.Log($"UploadFile: Moved failed file to: {destPath}");
            }
            catch (Exception e)
            {
                Debug.LogError($"UploadFile: Failed to move file to failed_uploads: {e.Message}");
            }

            onComplete?.Invoke(false);
        }
    }

    private UploadQueueData LoadQueueFromFile()
    {
        try
        {
            if (File.Exists(uploadQueuePath))
            {
                string jsonContent;
                lock (queueLock)
                {
                    jsonContent = File.ReadAllText(uploadQueuePath);
                }
                return JsonUtility.FromJson<UploadQueueData>(jsonContent);
            }
        }
        catch (Exception e)
        {
            Debug.LogError($"Failed to load upload queue from file: {e.Message}");
        }
        return new UploadQueueData { queue = new UploadItem[0], version = "1.0.0" };
    }

    public void AddToUploadQueue(string filePath, string fileHash)
    {
        UploadQueueData queueData = LoadQueueFromFile();
        var newItem = new UploadItem { filePath = filePath, fileHash = fileHash, retryCount = 0 };
        var updatedList = queueData.queue?.ToList() ?? new List<UploadItem>();
        updatedList.Add(newItem);
        queueData.queue = updatedList.ToArray();
        SaveUploadQueue(queueData);
    }

    private void RemoveFromUploadQueue(string fileHash)
    {
        UploadQueueData queueData = LoadQueueFromFile();
        var updatedList = queueData.queue.ToList();
        updatedList.RemoveAll(item => item.fileHash == fileHash);
        queueData.queue = updatedList.ToArray();
        SaveUploadQueue(queueData);
    }

}