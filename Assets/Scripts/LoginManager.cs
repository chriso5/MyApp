using TMPro;
using UnityEngine;
using UnityEngine.Networking; // We need this to talk to the server
using System.Text;            // We need this to format the data

// Helper class to read the JSON token sent back from Python
[System.Serializable]
public class AuthResponse
{
    public string token;
    public string companyId;
    public string error;
}

public class LoginManager : MonoBehaviour
{
    [Header("UI References")]
    public TMP_InputField accessKeyInput; 
    public TMP_InputField passwordInput;  
    public FileUploader fileUploader; 

    [Header("UI Panels (The Swap)")]
    [Tooltip("Drag your Login Canvas here")]
    public GameObject loginScreen;
    [Tooltip("Drag your Recording UI/Menu here")]
    public GameObject recordingScreen;

    /// <summary>
    /// Called when the user presses the Login button.
    /// </summary>
    public void Login()
    {
        if (accessKeyInput == null || passwordInput == null)
        {
            Debug.LogError("LoginManager: UI Inputs are not assigned.");
            return;
        }

        string username = accessKeyInput.text?.Trim();
        string password = passwordInput.text?.Trim();

        // If either input is empty, do not allow login.
        if (string.IsNullOrEmpty(username) || string.IsNullOrEmpty(password))
        {
            Debug.LogWarning("LoginManager: Username or Password empty. Login blocked.");
            return;
        }

        // Start the actual network check across the room to your Mac
        StartCoroutine(PerformLogin(username, password));
    }

    private System.Collections.IEnumerator PerformLogin(string username, string password)
    {
        // IMPORTANT: Make sure this IP matches your Mac exactly!
        string loginUrl = "http://192.168.1.155:3000/auth/login"; 
        
        // Format the username and password as a JSON package
        string jsonBody = $"{{\"username\":\"{username}\", \"password\":\"{password}\"}}";
        
        using (UnityWebRequest www = new UnityWebRequest(loginUrl, "POST"))
        {
            byte[] bodyRaw = Encoding.UTF8.GetBytes(jsonBody);
            www.uploadHandler = new UploadHandlerRaw(bodyRaw);
            www.downloadHandler = new DownloadHandlerBuffer();
            www.SetRequestHeader("Content-Type", "application/json");

            Debug.Log($"Knocking on Python auth door for user: {username}...");
            yield return www.SendWebRequest();

            if (www.result == UnityWebRequest.Result.Success)
            {
                // Success! We passed the bouncer. Grab the token from the response.
                AuthResponse response = JsonUtility.FromJson<AuthResponse>(www.downloadHandler.text);
                
                // Save the JWT token into the headset's memory
                PlayerPrefs.SetString("jwt_token", response.token);
                PlayerPrefs.Save();
                
                Debug.Log("Login Success! Token saved in pocket. Swapping UI screens...");
                
                // --- THIS IS THE NEW MAGIC SWAP ---
                if (loginScreen != null) loginScreen.SetActive(false);    // Hide Login
                if (recordingScreen != null) recordingScreen.SetActive(true); // Show Recording Menu
            }
            else
            {
                // We failed the check. Print the error so we can see why.
                Debug.LogError("Bouncer said no! Error: " + www.error + " | Server reply: " + www.downloadHandler.text);
            }
        }
    }
}