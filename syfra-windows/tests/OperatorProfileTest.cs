using System;
using System.IO;
using System.Linq;
using System.Text;
using SyfraDesktop;

internal static class OperatorProfileTest
{
    private static void Require(bool ok, string message) { if (!ok) throw new Exception(message); }
    private static void Reject<T>(Action test) where T : Exception
    {
        try { test(); } catch (T) { return; }
        throw new Exception("Expected " + typeof(T).Name);
    }

    public static int Main()
    {
        string dir = Path.Combine(Path.GetTempPath(),"syfra-profile-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        try {
            OperatorSettings current = OperatorStore.LoadFrom(dir);
            Require(current.SelectedScope == "paper", "Initial scope");
            current.LicenseKey = "dummy-local-license";
            current.Provider = "claude"; current.Model = "model-v1";
            current.ClaudeApiKey = "fake-claude-key";
            current.McpMode = "custom"; current.McpUrl = "https://example.invalid/mcp";
            current.McpTools = new[] {"read"}; current.McpToken = "dummy-bearer";
            current.Account("bybit","mainnet").ApiKey = "mock-bybit-key";
            current.Account("bybit","mainnet").ApiSecret = "mock-bybit-secret";
            current.Account("bingx","vst").ApiKey = "mock-bingx-key";
            current.Account("bingx","vst").ApiSecret = "mock-bingx-secret";
            OperatorStore.SaveTo(dir,current);
            var reloaded = OperatorStore.LoadFrom(dir);
            Require(reloaded.LicenseKey == current.LicenseKey && reloaded.McpToken == current.McpToken &&
                reloaded.Provider == "claude" && reloaded.ClaudeApiKey == current.ClaudeApiKey &&
                reloaded.Account("bybit","mainnet").ApiSecret == "mock-bybit-secret" &&
                reloaded.Account("bingx","vst").ApiSecret == "mock-bingx-secret" &&
                reloaded.Account("bingx","mainnet").ApiKey == "", "DPAPI round trip with independent accounts");
            Require(reloaded.AgentConfig().Count == 5 && !reloaded.AgentConfig().ContainsKey("mcpToken"), "Agent projection");
            string target = Path.Combine(dir,"operator.v1.dpapi");
            byte[] encrypted = File.ReadAllBytes(target);
            string blob = Encoding.UTF8.GetString(encrypted);
            Require(!new[]{current.LicenseKey,current.ClaudeApiKey,current.McpToken,"mock-bybit-secret","mock-bingx-secret"}.Any(blob.Contains),
                "Profile contains cleartext");
            reloaded.LicenseKey = "rotated"; OperatorStore.SaveTo(dir,reloaded);
            Reject<InvalidOperationException>(delegate { OperatorStore.SaveTo(dir,current); });
            Require(OperatorStore.LoadFrom(dir).LicenseKey == "rotated", "Revision check lost the winner's changes");
            Reject<ArgumentException>(delegate { OperatorSettings.ValidateMcp("http://example.invalid/mcp"); });
            Reject<ArgumentException>(delegate { OperatorSettings.ValidateMcp("https://example.invalid/?api_key=placeholder"); });
            Reject<ArgumentException>(delegate { OperatorSettings.ValidateMcp("https://user@example.invalid/mcp"); });
            OperatorSettings.ValidateMcp("http://127.0.0.1:3000/mcp");
            encrypted[encrypted.Length-1] ^= 1; File.WriteAllBytes(target,encrypted);
            Reject<InvalidDataException>(delegate { OperatorStore.LoadFrom(dir); });
            Require(encrypted.SequenceEqual(File.ReadAllBytes(target)), "Corrupt profiles were overwritten");
            Console.WriteLine("Windows CurrentUser DPAPI, scope, validation and concurrent update checks passed.");
            return 0;
        } finally { Directory.Delete(dir,true); }
    }
}
