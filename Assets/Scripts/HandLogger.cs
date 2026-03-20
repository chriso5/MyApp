using UnityEngine;
using System.IO;
using System.Collections.Generic;
using Newtonsoft.Json;
using TMPro;

public class HandLogger : MonoBehaviour
{
    private string logFilePath;
    private StreamWriter writer;
    private OVRHand leftHand, rightHand;
    private OVRSkeleton leftSkeleton, rightSkeleton;
    public TMP_Text Timedate;
    private bool isLogging = false;
    private float startTime;

    public void StartLogging(string outputFolder)
    {
        if (isLogging) return;

        // Set up file path
        string fileName = Path.GetFileName(outputFolder) + ".json"; // Match folder name
        logFilePath = Path.Combine(outputFolder, fileName);
        writer = new StreamWriter(logFilePath, true);

        Debug.Log("📝 Logging hand data to: " + logFilePath);

        // Detect hands
        foreach (var hand in FindObjectsOfType<OVRHand>())
        {
            var type = hand.GetHand();
            if (type == OVRPlugin.Hand.HandLeft) leftHand = hand;
            if (type == OVRPlugin.Hand.HandRight) rightHand = hand;
        }

        // Detect skeletons
        foreach (var skeleton in FindObjectsOfType<OVRSkeleton>())
        {
            var hand = skeleton.GetComponent<OVRHand>();
            if (hand == null) continue;

            var type = hand.GetHand();
            if (type == OVRPlugin.Hand.HandLeft) leftSkeleton = skeleton;
            if (type == OVRPlugin.Hand.HandRight) rightSkeleton = skeleton;
        }

        isLogging = true;
        startTime = Time.time;
    }

    public void StopLogging()
    {
        if (!isLogging) return;

        isLogging = false;
        writer?.Close();
        writer = null;

        if (Timedate != null)
            Timedate.text = "0.00";
    }

    private void Update()
    {
        if (!isLogging || leftSkeleton == null || rightSkeleton == null || leftHand == null || rightHand == null) return;
        if (!leftHand.IsTracked && !rightHand.IsTracked) return;
        if (writer == null) return;

        var logData = new
        {
            timestamp = Time.time - startTime,
            left_hand = leftHand.IsTracked ? GetHandData(leftSkeleton) : null,
            right_hand = rightHand.IsTracked ? GetHandData(rightSkeleton) : null
        };

        try
        {
            if (Timedate != null)
                Timedate.text = (Time.time - startTime).ToString("F2");

            writer.WriteLine(JsonConvert.SerializeObject(logData));
            writer.Flush();
        }
        catch (System.Exception ex)
        {
            Debug.LogError("Logging failed: " + ex.Message);
        }
    }

    private Dictionary<string, object> GetHandData(OVRSkeleton skeleton)
    {
        var joints = new List<Dictionary<string, object>>();
        var boneMap = new Dictionary<OVRSkeleton.BoneId, int>();
        int index = 0;

        foreach (var joint in skeleton.Bones)
        {
            if (joint == null) continue;
            joints.Add(new Dictionary<string, object>
            {
                { "id", joint.Id.ToString() },
                { "position", new { joint.Transform.position.x, joint.Transform.position.y, joint.Transform.position.z } },
                { "rotation", new { joint.Transform.rotation.eulerAngles.x, joint.Transform.rotation.eulerAngles.y, joint.Transform.rotation.eulerAngles.z } }
            });

            boneMap[joint.Id] = index++;
        }

        var edges = new List<int[]>();
        foreach (var joint in skeleton.Bones)
        {
            var parentId = GetParentBoneId(joint.Id);
            if (boneMap.ContainsKey(parentId) && boneMap.ContainsKey(joint.Id))
                edges.Add(new[] { boneMap[parentId], boneMap[joint.Id] });
        }

        return new Dictionary<string, object>
        {
            { "vertices", joints },
            { "edges", edges }
        };
    }

    private OVRSkeleton.BoneId GetParentBoneId(OVRSkeleton.BoneId id)
    {
        return id switch
        {
            OVRSkeleton.BoneId.Hand_Thumb0 => OVRSkeleton.BoneId.Hand_WristRoot,
            OVRSkeleton.BoneId.Hand_Thumb1 => OVRSkeleton.BoneId.Hand_Thumb0,
            OVRSkeleton.BoneId.Hand_Thumb2 => OVRSkeleton.BoneId.Hand_Thumb1,
            OVRSkeleton.BoneId.Hand_Thumb3 => OVRSkeleton.BoneId.Hand_Thumb2,
            OVRSkeleton.BoneId.Hand_Index1 => OVRSkeleton.BoneId.Hand_WristRoot,
            OVRSkeleton.BoneId.Hand_Index2 => OVRSkeleton.BoneId.Hand_Index1,
            OVRSkeleton.BoneId.Hand_Index3 => OVRSkeleton.BoneId.Hand_Index2,
            OVRSkeleton.BoneId.Hand_Middle1 => OVRSkeleton.BoneId.Hand_WristRoot,
            OVRSkeleton.BoneId.Hand_Middle2 => OVRSkeleton.BoneId.Hand_Middle1,
            OVRSkeleton.BoneId.Hand_Middle3 => OVRSkeleton.BoneId.Hand_Middle2,
            OVRSkeleton.BoneId.Hand_Ring1 => OVRSkeleton.BoneId.Hand_WristRoot,
            OVRSkeleton.BoneId.Hand_Ring2 => OVRSkeleton.BoneId.Hand_Ring1,
            OVRSkeleton.BoneId.Hand_Ring3 => OVRSkeleton.BoneId.Hand_Ring2,
            OVRSkeleton.BoneId.Hand_Pinky0 => OVRSkeleton.BoneId.Hand_WristRoot,
            OVRSkeleton.BoneId.Hand_Pinky1 => OVRSkeleton.BoneId.Hand_Pinky0,
            OVRSkeleton.BoneId.Hand_Pinky2 => OVRSkeleton.BoneId.Hand_Pinky1,
            OVRSkeleton.BoneId.Hand_Pinky3 => OVRSkeleton.BoneId.Hand_Pinky2,
            _ => OVRSkeleton.BoneId.Invalid
        };
    }

    private void OnDestroy()
    {
        StopLogging();
    }
}