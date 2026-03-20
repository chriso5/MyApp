using System.IO;
using System.IO.Compression;
using UnityEngine;

public static class ZipUtility
{
    public static string ZipFolder(string folderPath, string zipFileName)
    {
        if (!Directory.Exists(folderPath)) { Debug.LogError($"Folder does not exist: {folderPath}"); return null; }

        string zipPath = Path.Combine(Application.persistentDataPath, zipFileName);
        try
        {
            if (!Directory.Exists(Application.persistentDataPath))
            {
                Directory.CreateDirectory(Application.persistentDataPath);
            }

            if (File.Exists(zipPath))
                File.Delete(zipPath);

            ZipFile.CreateFromDirectory(folderPath, zipPath, System.IO.Compression.CompressionLevel.Optimal, false);
            Debug.Log($"ZIP file created at: {zipPath}");
            return zipPath;
        }
        catch (System.Exception e)
        {
            Debug.LogError($"Failed to create ZIP file: {e.Message}");
            return null;
        }
    }

}