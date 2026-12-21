using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web;
using System.Web.Script.Serialization;

namespace SyfraDesktop
{
    internal sealed class AccountCredentials
    {
        public string ApiKey { get; set; }
        public string ApiSecret { get; set; }
        public AccountCredentials() { ApiKey = ""; ApiSecret = ""; }
    }

    internal sealed class OperatorSettings
    {
        public int Version { get; set; }
        public string PythonPath { get; set; }
        public string StateDirectory { get; set; }
        public string WheelPath { get; set; }
        public string ProofPath { get; set; }
        public string SelectedScope { get; set; }
        public string LicenseKey { get; set; }
        public string Provider { get; set; }
        public string Model { get; set; }
        public string CodexApiKey { get; set; }
        public string ClaudeApiKey { get; set; }
        public string McpMode { get; set; }
        public string McpUrl { get; set; }
        public string[] McpTools { get; set; }
        public string McpToken { get; set; }
        public Dictionary<string, AccountCredentials> Accounts { get; set; }
        internal string LoadedRevision;
        internal static readonly string[] Venues = {"bybit/mainnet", "bybit/testnet", "bingx/mainnet", "bingx/vst"};
        internal static string Scope(string venue) { return venue + "/" + venue.Replace("/", "-"); }

        public OperatorSettings()
        {
            Version = 1; PythonPath = ""; WheelPath = ""; ProofPath = "";
            StateDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Syfra", "state");
            SelectedScope = "paper"; LicenseKey = ""; Provider = "codex"; Model = "";
            McpMode = "official"; McpUrl = ""; McpTools = new string[0]; McpToken = "";
            CodexApiKey = ""; ClaudeApiKey = "";
            Accounts = new Dictionary<string, AccountCredentials>(StringComparer.Ordinal);
        }

        public AccountCredentials Account(string venue, string environment)
        {
            string target = venue + "/" + environment;
            if (!Venues.Contains(target)) throw new ArgumentException("Destino de conta inválido.");
            AccountCredentials creds;
            if (!Accounts.TryGetValue(target, out creds)) Accounts.Add(target, creds = new AccountCredentials());
            return creds;
        }

        public Dictionary<string, object> AgentConfig()
        {
            return new Dictionary<string, object> {
                {"provider", Provider}, {"model", Model}, {"mcpMode", McpMode},
                {"mcpUrl", McpMode == "custom" ? McpUrl : ""}, {"mcpTools", McpMode == "custom" ? McpTools : new string[0]}
            };
        }

        internal static void ValidateSecret(string value, int bytes, string field)
        {
            if (value == null || Encoding.UTF8.GetByteCount(value) > bytes || value.Any(Char.IsControl))
                throw new ArgumentException("Valor inválido em " + field + ".");
        }

        internal static void ValidateMcp(string raw)
        {
            Uri url; IPAddress ip;
            if (String.IsNullOrEmpty(raw) || raw.Length > 2048 || raw.Any(Char.IsWhiteSpace) ||
                raw.IndexOfAny(new char[]{'#', '\\', '"', '\'', '<', '>', '$', '`', '{', '}'}) >= 0 ||
                !Uri.TryCreate(raw, UriKind.Absolute, out url) || url.Port == 0 ||
                url.UserInfo.Length > 0 || String.IsNullOrEmpty(url.Host))
                throw new ArgumentException("Informe a URL do MCP sem credenciais nem fragmento.");
            bool local = url.DnsSafeHost.Equals("localhost", StringComparison.OrdinalIgnoreCase) ||
                (IPAddress.TryParse(url.DnsSafeHost.Trim('[', ']'), out ip) && IPAddress.IsLoopback(ip));
            if (url.Scheme != Uri.UriSchemeHttps && !(url.Scheme == Uri.UriSchemeHttp && local))
                throw new ArgumentException("Use HTTPS para o MCP remoto ou HTTP em loopback.");
            var blocked = new[] {"access_token","token","bearer","api_key","apikey","key","password","secret","authorization"};
            foreach (string key in HttpUtility.ParseQueryString(url.Query).AllKeys)
                if (key != null && blocked.Contains(key.ToLowerInvariant().Replace('-', '_')))
                    throw new ArgumentException("Use o campo Token para a credencial do MCP.");
        }

        internal void Validate()
        {
            if (Version != 1) throw new ArgumentException("Versão de configurações incompatível.");
            if (Provider != "codex" && Provider != "claude") throw new ArgumentException("Selecione o agente de pesquisa.");
            if (Model == null || (Model.Length > 0 && !Regex.IsMatch(Model, @"\A[a-zA-Z0-9][a-zA-Z0-9._:/\[\]-]{0,127}\z")))
                throw new ArgumentException("Identificador de modelo inválido.");
            if (McpMode != "official" && McpMode != "custom" && McpMode != "none")
                throw new ArgumentException("Selecione o servidor MCP.");
            if (McpMode == "custom") ValidateMcp(McpUrl);
            if (McpTools == null || McpTools.Length > 64 || McpTools.Any(t => t == null || !Regex.IsMatch(t, @"\A[A-Za-z0-9_.-]{1,128}\z")) ||
                McpTools.Distinct(StringComparer.Ordinal).Count() != McpTools.Length)
                throw new ArgumentException("Informe até 64 nomes distintos de ferramentas MCP.");
            ValidateSecret(LicenseKey, 16384, "licença");
            ValidateSecret(CodexApiKey, 4096, "chave do Codex");
            ValidateSecret(ClaudeApiKey, 4096, "chave do Claude");
            ValidateSecret(McpToken, 8192, "token do MCP");
            if (SelectedScope != "paper" && !Venues.Select(Scope).Contains(SelectedScope))
                throw new ArgumentException("Destino do Monitor inválido.");
            if (Accounts == null || Accounts.Keys.Except(Venues).Any())
                throw new ArgumentException("Conta fora dos destinos disponíveis.");
            foreach (var account in Accounts.Values) {
                if (account == null) throw new ArgumentException("Configuração de conta inválida.");
                ValidateSecret(account.ApiKey, 512, "API key");
                ValidateSecret(account.ApiSecret, 512, "API secret");
                if ((account.ApiKey.Length == 0) != (account.ApiSecret.Length == 0))
                    throw new ArgumentException("Preencha a API key e o secret da conta, ou limpe os dois campos para removê-los.");
            }
            foreach (var path in new[]{PythonPath, StateDirectory, WheelPath, ProofPath}) {
                if (path == null || (path.Length > 0 && (!Regex.IsMatch(path, @"\A[A-Za-z]:[\\/]") ||
                    path.IndexOfAny(Path.GetInvalidPathChars()) >= 0 || path.Length > 2048)))
                    throw new ArgumentException("Use um caminho absoluto em uma unidade local para o runtime.");
            }
            if (PythonPath.Length > 0 && !Path.GetFileName(PythonPath).Equals("python.exe", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("Selecione o python.exe do ambiente virtual.");
        }
    }

    internal static class OperatorStore
    {
        internal static readonly string Folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Syfra", "desktop");
        private static readonly byte[] Entropy = Encoding.UTF8.GetBytes("syfra.desktop.operator.v1");
        private static JavaScriptSerializer Json() { return new JavaScriptSerializer { MaxJsonLength = 262144 }; }
        private static string Revision(byte[] content)
        {
            using (var sha = SHA256.Create()) return Convert.ToBase64String(sha.ComputeHash(content));
        }
        private static byte[] Read(string profile)
        {
            try {
                using (var stream = new FileStream(profile, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete)) {
                    if (stream.Length > 512 * 1024) throw new InvalidDataException("Perfil do operador inválido.");
                    using (var reader = new BinaryReader(stream)) return reader.ReadBytes((int)stream.Length);
                }
            } catch (FileNotFoundException) { return null; } catch (DirectoryNotFoundException) { return null; }
        }
        public static OperatorSettings Load() { return LoadFrom(Folder); }
        internal static OperatorSettings LoadFrom(string directory)
        {
            byte[] encrypted = Read(Path.Combine(directory, "operator.v1.dpapi"));
            if (encrypted == null) return new OperatorSettings();
            byte[] plain = null;
            try {
                plain = ProtectedData.Unprotect(encrypted, Entropy, DataProtectionScope.CurrentUser);
                OperatorSettings settings = Json().Deserialize<OperatorSettings>(new UTF8Encoding(false, true).GetString(plain));
                if (settings == null) throw new InvalidDataException();
                settings.Validate();
                settings.LoadedRevision = Revision(encrypted);
                return settings;
            } catch (Exception ex) {
                if (!(ex is CryptographicException || ex is ArgumentException || ex is InvalidOperationException || ex is InvalidDataException)) throw;
                throw new InvalidDataException("Não foi possível abrir o perfil deste usuário Windows.");
            } finally { if (plain != null) Array.Clear(plain, 0, plain.Length); }
        }
        public static void Save(OperatorSettings settings) { SaveTo(Folder, settings); }
        internal static void SaveTo(string directory, OperatorSettings settings)
        {
            settings.Validate();
            Directory.CreateDirectory(directory);
            string profile = Path.Combine(directory, "operator.v1.dpapi");
            using (var fileLock = new FileStream(Path.Combine(directory, "profile.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None)) {
                byte[] prior = Read(profile);
                if ((prior == null ? null : Revision(prior)) != settings.LoadedRevision)
                    throw new InvalidOperationException("Outro processo salvou o perfil. Reabra as configurações para usar a versão atual.");
                byte[] plain = Encoding.UTF8.GetBytes(Json().Serialize(settings));
                byte[] encrypted;
                try { encrypted = ProtectedData.Protect(plain, Entropy, DataProtectionScope.CurrentUser); }
                finally { Array.Clear(plain, 0, plain.Length); }
                string tmp = Path.Combine(directory, Guid.NewGuid().ToString("N") + ".tmp");
                try {
                    using (var f = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                        f.Write(encrypted, 0, encrypted.Length);
                        f.Flush(true);
                    }
                    if (prior == null) File.Move(tmp, profile); else File.Replace(tmp, profile, null);
                    settings.LoadedRevision = Revision(encrypted);
                } finally { if (File.Exists(tmp)) File.Delete(tmp); }
            }
        }
    }
}
