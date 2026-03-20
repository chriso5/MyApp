using UnityEngine;
using UnityEngine.UI;
using System.Collections;
using System.IO;
using TMPro;
using UnityEngine.Android;
using UnityEngine.Networking;

public class TestDummyScreenRecorder : MonoBehaviour
{
    public string serverUrl = "http://34.90.108.249:3000/upload"; // Change to your actual server address
                                                                 // Make sure to setup the server to accept file uploads

    private bool isTransfered = false;
    private string outputPath;

    void Start()
    {
        string path = Path.Combine(Application.persistentDataPath, "dummy_video_failed.json");

        // This just writes plain text to a file with an .mp4 extension
        File.WriteAllText(path, "This is a fake MP4 file for testing purposes.");

        Debug.Log($"Dummy MP4 file created at: {path}");

        StartCoroutine(RetryLoop(10)); // Start the retry loop for failed uploads

    }

    void Update()
    {
        if (!isTransfered)
        {
            StartCoroutine(UploadWithRetry("dummy_video_failed.json"));
            isTransfered = true;
        } 
        
    }

    
    // Move file to a custom folder after a delay
    IEnumerator UploadWithRetry(string filename)
    {
        yield return new WaitForSeconds(2.5f);  // Wait for file to be saved
        string source = Path.Combine(Application.persistentDataPath, filename);
        byte[] fileData = File.ReadAllBytes(source);
        WWWForm form = new WWWForm();
        form.AddBinaryData("file", fileData, Path.GetFileName(source), "application/json");

        UnityWebRequest www = UnityWebRequest.Post(serverUrl, form);
        www.timeout = 30; // seconds

        Debug.Log("Uploading...!");
        yield return www.SendWebRequest();

        int attempts = 0;
        int maxRetries = 3;
        bool isUploadSuccess = false;

        // Retry logic for upload
        while(attempts < maxRetries && !isUploadSuccess)
        {
            if (www.result == UnityWebRequest.Result.ConnectionError || www.result == UnityWebRequest.Result.ProtocolError)
            {
                Debug.LogError("Upload failed: " + www.error);
                attempts++;
                Debug.Log($"Retrying upload... Attempt {attempts}/{maxRetries}");
                yield return new WaitForSeconds(2); // wait before retrying
                www = UnityWebRequest.Post(serverUrl, form);
                yield return www.SendWebRequest();
            }
            else
            {
                isUploadSuccess = true;
            }
        }

        // Check if max retries reached and upload still failed
        // If so, log an error and exit the coroutine
        if (attempts == maxRetries && !isUploadSuccess)
        {
            Debug.LogError("Max retries reached. Upload failed.");

            string failedDir = Path.Combine(Application.persistentDataPath, "failed_uploads");
            if (!Directory.Exists(failedDir))
                Directory.CreateDirectory(failedDir);

            string destPath = Path.Combine(failedDir, Path.GetFileName(filename));

            try
            {
                File.Move(source, destPath);
                Debug.Log($"Moved failed file to: {destPath}");
            }
            catch (System.Exception e)
            {
                Debug.LogError("Failed to move file to failed_uploads: " + e.Message);
            }
            yield break;
        }

        Debug.Log("Server response: " + www.downloadHandler.text);

        // If upload was successful, delete the file from the source
        if (www.result == UnityWebRequest.Result.Success)
        {
            Debug.Log("Upload complete!");
            try
            {
                File.Delete(source);
                Debug.Log("File deleted from source.");
            }
            catch (System.Exception ex)
            {
                Debug.LogError("Failed to delete file: " + ex.Message);
            }
        }
    }

    IEnumerator RetryFailedUploads()
    {
        string failedDir = Path.Combine(Application.persistentDataPath, "failed_uploads");

        if (!Directory.Exists(failedDir)) yield break;

        string[] files = Directory.GetFiles(failedDir);

        foreach (string file in files)
        {
            yield return UploadWithRetry(file); // Your existing retry logic will handle cleanup
        }
    }

    IEnumerator RetryLoop(float intervalSeconds = 600f) // 10 minutes
    {
        while (true)
        {
            Debug.Log("Checking for failed uploads...");
            yield return RetryFailedUploads(); // try re-uploading files
            yield return new WaitForSeconds(intervalSeconds);
        }
    }


}
