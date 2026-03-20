using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEngine;

public class FileDeleter : MonoBehaviour
{
    public static FileDeleter Instance { get; private set; }
    private string deleteQueuePath; private readonly object queueLock = new object();

    [System.Serializable]
    private struct DeleteQueueData
    {
        public DeleteItem[] queue;
        public string version;
    }

    [System.Serializable]
    private struct DeleteItem
    {
        public string zipPath;
        public string folderPath;
    }

    private void Awake()
    {
        if (Instance != null && Instance != this)
            Destroy(this.gameObject);
        else
            Instance = this;

        deleteQueuePath = Path.Combine(Application.persistentDataPath, "deleteQueue.json");
    }

    void Start()
    {
        StartCoroutine(ProcessDeleteQueueLoop());
    }

    public IEnumerator ProcessDeleteQueueLoop()
    {
        while (true)
        {
            yield return ProcessDeleteQueue();
            yield return new WaitForSeconds(30f);
        }
    }

    private IEnumerator ProcessDeleteQueue()
    {
        DeleteQueueData queueData = LoadQueueFromFile();

        if (queueData.queue == null || queueData.queue.Length == 0)
        {
            yield break;
        }

        foreach (var item in queueData.queue.ToList())
        {
            yield return StartCoroutine(DeleteFiles(item.zipPath, item.folderPath));
        }
    }

    public void AddToDeleteQueue(string zipPath, string folderPath)
    {
        DeleteQueueData queueData = LoadQueueFromFile();
        var newItem = new DeleteItem { zipPath = zipPath, folderPath = folderPath };
        var updatedList = queueData.queue?.ToList() ?? new List<DeleteItem>();
        updatedList.Add(newItem);
        queueData.queue = updatedList.ToArray();
        SaveDeleteQueue(queueData);
    }

    private IEnumerator DeleteFiles(string zipPath, string folderPath)
    {
        bool deletedSomething = false;

        if (File.Exists(zipPath))
        {
            try
            {
                File.Delete(zipPath);
                Debug.Log($"Deleted zip: {zipPath}");
                deletedSomething = true;
            }
            catch (Exception e)
            {
                Debug.LogError($"Failed to delete ZIP: {e.Message}");
            }
        }
        else
        {
            Debug.LogWarning($"ZIP not found: {zipPath}");
        }

        if (Directory.Exists(folderPath))
        {
            try
            {
                Directory.Delete(folderPath, true);
                Debug.Log($"Deleted folder: {folderPath}");
                deletedSomething = true;
            }
            catch (Exception e)
            {
                Debug.LogError($"Failed to delete folder: {e.Message}");
            }
        }
        else
        {
            Debug.LogWarning($"Folder not found: {folderPath}");
        }

        if (deletedSomething)
        {
            RemoveFromDeleteQueue(zipPath);
        }

        yield return new WaitForSeconds(0.1f);
    }

    private DeleteQueueData LoadQueueFromFile()
    {
        try
        {
            if (File.Exists(deleteQueuePath))
            {
                string jsonContent;
                lock (queueLock)
                {
                    jsonContent = File.ReadAllText(deleteQueuePath);
                }
                return JsonUtility.FromJson<DeleteQueueData>(jsonContent);
            }
        }
        catch (Exception e)
        {
            Debug.LogError($"Failed to load delete queue: {e.Message}");
        }
        return new DeleteQueueData { queue = new DeleteItem[0], version = "1.0.0" };
    }

    private void SaveDeleteQueue(DeleteQueueData data)
    {
        try
        {
            string jsonContent = JsonUtility.ToJson(data, true);
            lock (queueLock)
            {
                File.WriteAllText(deleteQueuePath, jsonContent);
            }
        }
        catch (Exception e)
        {
            Debug.LogError($"Failed to save delete queue: {e.Message}");
        }
    }

    private void RemoveFromDeleteQueue(string zipPath)
    {
        var queueData = LoadQueueFromFile();
        var updatedList = queueData.queue.ToList();
        updatedList.RemoveAll(item => item.zipPath == zipPath);
        queueData.queue = updatedList.ToArray();
        SaveDeleteQueue(queueData);
    }

}