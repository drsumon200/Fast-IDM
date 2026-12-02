using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace FastIdmHost
{
    internal static class Program
    {
        private const string Host = "127.0.0.1";
        private const int Port = 9876;

        private static byte[] ReadFrame(Stream input)
        {
            byte[] lenBuf = new byte[4];
            int readTotal = 0;
            while (readTotal < 4)
            {
                int n = input.Read(lenBuf, readTotal, 4 - readTotal);
                if (n <= 0) return null;
                readTotal += n;
            }
            int len = BitConverter.ToInt32(lenBuf, 0);
            if (len <= 0 || len > 10 * 1024 * 1024) return null;

            byte[] payload = new byte[len];
            int offset = 0;
            while (offset < len)
            {
                int n = input.Read(payload, offset, len - offset);
                if (n <= 0) return null;
                offset += n;
            }
            return payload;
        }

        private static void WriteFrame(Stream output, string json)
        {
            byte[] data = Encoding.UTF8.GetBytes(json);
            byte[] lenBuf = BitConverter.GetBytes(data.Length);
            output.Write(lenBuf, 0, 4);
            output.Write(data, 0, data.Length);
            output.Flush();
        }

        private static bool IsPortOpen(int timeoutMs)
        {
            try
            {
                using (var client = new TcpClient())
                {
                    IAsyncResult ar = client.BeginConnect(Host, Port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(timeoutMs, false))
                    {
                        return false;
                    }
                    client.EndConnect(ar);
                    return true;
                }
            }
            catch
            {
                return false;
            }
        }

        private static bool TryPostDownload(byte[] jsonBytes, int timeoutMs)
        {
            if (!IsPortOpen(60)) return false;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create("http://" + Host + ":" + Port + "/download");
                req.Method = "POST";
                req.ContentType = "application/json";
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.ContentLength = jsonBytes.Length;
                req.Proxy = null;
                using (Stream reqStream = req.GetRequestStream())
                {
                    reqStream.Write(jsonBytes, 0, jsonBytes.Length);
                }
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode >= 200 && (int)resp.StatusCode < 300;
                }
            }
            catch
            {
                return false;
            }
        }

        private static bool CheckHealth()
        {
            if (!IsPortOpen(40)) return false;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create("http://" + Host + ":" + Port + "/health");
                req.Method = "GET";
                req.Timeout = 300;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode == 200;
                }
            }
            catch
            {
                return false;
            }
        }

        private static string FindAppExe()
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string[] candidates = new[]
            {
                Path.Combine(baseDir, "FastDownloadManager.exe"),
                Path.Combine(baseDir, "dist", "FastDownloadManager", "FastDownloadManager.exe"),
                Path.Combine(baseDir, "dist", "FastDownloadManager.exe")
            };
            foreach (string path in candidates)
            {
                if (File.Exists(path)) return path;
            }
            return null;
        }

        private static string ToBase64Url(byte[] data)
        {
            return Convert.ToBase64String(data).Replace('+', '-').Replace('/', '_').TrimEnd('=');
        }

        private static int Main()
        {
            Stream stdin = Console.OpenStandardInput();
            Stream stdout = Console.OpenStandardOutput();

            try
            {
                byte[] payloadBytes = ReadFrame(stdin);
                if (payloadBytes == null || payloadBytes.Length == 0)
                {
                    WriteFrame(stdout, "{\"ok\":false,\"error\":\"Empty message\"}");
                    return 0;
                }

                string jsonText = Encoding.UTF8.GetString(payloadBytes);
                if (!jsonText.Contains("http://") && !jsonText.Contains("https://"))
                {
                    WriteFrame(stdout, "{\"ok\":false,\"error\":\"Invalid URL\"}");
                    return 0;
                }

                // 1. Fast warm check
                if (TryPostDownload(payloadBytes, 800))
                {
                    WriteFrame(stdout, "{\"ok\":true,\"launched\":false}");
                    return 0;
                }

                // 2. App stopped -> launch it immediately with the download payload
                string appExe = FindAppExe();
                if (string.IsNullOrEmpty(appExe))
                {
                    WriteFrame(stdout, "{\"ok\":false,\"error\":\"FastDownloadManager.exe not found\"}");
                    return 0;
                }

                string b64 = ToBase64Url(payloadBytes);
                var psi = new ProcessStartInfo
                {
                    FileName = appExe,
                    Arguments = "--launched-by-host --enqueue-b64 " + b64,
                    WorkingDirectory = Path.GetDirectoryName(appExe),
                    UseShellExecute = true
                };
                Process.Start(psi);

                // Wait until GUI HTTP bridge is ready (or up to 12s)
                var sw = Stopwatch.StartNew();
                while (sw.ElapsedMilliseconds < 12000)
                {
                    if (CheckHealth())
                    {
                        WriteFrame(stdout, "{\"ok\":true,\"launched\":true}");
                        return 0;
                    }
                    Thread.Sleep(35);
                }

                WriteFrame(stdout, "{\"ok\":false,\"error\":\"App launch timed out\"}");
                return 0;
            }
            catch (Exception ex)
            {
                try
                {
                    string safe = (ex.Message ?? "error").Replace("\\", "\\\\").Replace("\"", "\\\"");
                    WriteFrame(stdout, "{\"ok\":false,\"error\":\"" + safe + "\"}");
                }
                catch
                {
                }
                return 1;
            }
        }
    }
}
