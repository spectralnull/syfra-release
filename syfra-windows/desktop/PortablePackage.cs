using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace SyfraDesktop {
    internal static class PortablePackage {
        private const long PayloadLimit = 512L * 1024 * 1024;
        private const int TrailerSize = 56;
        private const string ManifestName = "MANIFEST.sha256";
        private const string Magic = "SYFRA_PORTABLE_1";
        private static readonly Regex SafePath = new Regex(@"\A[A-Za-z0-9._@+ /-]+\z", RegexOptions.CultureInvariant);
        private static readonly Regex Device = new Regex(@"\A(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|\z)", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        internal static string LaunchView(string[] args) {
            if (args.Length == 0) return "";
            if (args.Length == 1) {
                foreach (var view in new[] {"pesquisa", "flow"}) {
                    if (String.Equals(args[0], "/" + view, StringComparison.OrdinalIgnoreCase) ||
                        String.Equals(args[0], "syfra-windows://" + view, StringComparison.OrdinalIgnoreCase) ||
                        String.Equals(args[0], "syfra-windows://" + view + "/", StringComparison.OrdinalIgnoreCase))
                        return view;
                }
            }
            return null;
        }

        internal static bool StartIfBundled(string[] args) {
            string cache = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Syfra", "portable");
            string folder = Prepare(Assembly.GetExecutingAssembly().Location, cache);
            if (folder == null) return false;
            string view = LaunchView(args);
            if (view == null) return true;
            using (Process child = Process.Start(new ProcessStartInfo(Path.Combine(folder, "syfra.exe"), view.Length == 0 ? "" : "/" + view) {
                WorkingDirectory = folder, UseShellExecute = false
            })) { if (child == null) throw new IOException("O Windows não iniciou o syfra extraído."); }
            return true;
        }

        private static InvalidDataException Invalid() {
            return new InvalidDataException("O pacote portátil do syfra está incompleto ou foi alterado. Copie novamente a distribuição.");
        }

        private static string Hex(byte[] bytes) {
            return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
        }

        private static string Digest(Stream input) {
            using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(input));
        }

        // A self-extracting PE places the ZIP after the last section. ZipArchive's
        // offsets are relative to the ZIP, so it only sees this seekable view.
        private sealed class Slice : Stream {
            private readonly Stream file;
            private readonly long start, size;
            private long cursor;
            internal Slice(Stream source, long offset, long length) { file = source; start = offset; size = length; }
            public override bool CanRead { get { return true; } }
            public override bool CanSeek { get { return true; } }
            public override bool CanWrite { get { return false; } }
            public override long Length { get { return size; } }
            public override long Position { get { return cursor; } set { Seek(value, SeekOrigin.Begin); } }
            public override long Seek(long offset, SeekOrigin origin) {
                long basis = origin == SeekOrigin.End ? size : origin == SeekOrigin.Current ? cursor : 0;
                long next = checked(basis + offset);
                if (next < 0 || next > size) throw Invalid();
                return cursor = next;
            }
            public override int Read(byte[] buffer, int offset, int count) {
                file.Position = start + cursor;
                int got = file.Read(buffer, offset, (int)Math.Min(count, size - cursor));
                cursor += got;
                return got;
            }
            public override void Flush() {}
            public override void SetLength(long value) { throw new NotSupportedException(); }
            public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
        }

        private static long CoreEnd(FileStream file) {
            using (var reader = new BinaryReader(file, Encoding.UTF8, true)) {
                if (reader.ReadUInt16() != 0x5a4d) throw Invalid();
                file.Position = 60;
                long pe = reader.ReadUInt32();
                if (pe + 24 > file.Length) throw Invalid();
                file.Position = pe;
                if (reader.ReadUInt32() != 0x4550 || reader.ReadUInt16() != 0x8664) throw Invalid();
                int count = reader.ReadUInt16();
                if (count < 1 || count > 96) throw Invalid();
                file.Position = pe + 20;
                long table = pe + 24 + reader.ReadUInt16();
                long end = 0;
                for (int i = 0; i < count; i++) {
                    file.Position = table + i * 40 + 16;
                    end = Math.Max(end, (long)reader.ReadUInt32() + reader.ReadUInt32());
                }
                if (end < table || end > 4L * 1024 * 1024 || end > file.Length) throw Invalid();
                return end;
            }
        }

        internal static string Prepare(string executable, string cache) {
            using (var file = new FileStream(executable, FileMode.Open, FileAccess.Read, FileShare.Read)) {
                long coreLength = CoreEnd(file);
                if (coreLength == file.Length) return null;
                long length = file.Length - coreLength - TrailerSize;
                if (length <= 0 || length > PayloadLimit) throw Invalid();
                file.Position = file.Length - TrailerSize;
                string digest;
                using (var reader = new BinaryReader(file, Encoding.ASCII, true)) {
                    digest = Hex(reader.ReadBytes(32));
                    if (reader.ReadInt64() != length || Encoding.ASCII.GetString(reader.ReadBytes(16)) != Magic) throw Invalid();
                }
                using (var payload = new Slice(file, coreLength, length)) {
                    if (Digest(payload) != digest) throw Invalid();
                    payload.Position = 0;
                    using (var archive = new ZipArchive(payload, ZipArchiveMode.Read, true)) {
                        var manifest = ReadManifest(archive);
                        using (var core = new Slice(file, 0, coreLength))
                            if (manifest["syfra.exe"] != Digest(core)) throw Invalid();
                        cache = Path.GetFullPath(cache);
                        EnsureDirectory(cache);
                        string folder = Path.Combine(cache, digest);
                        using (LockCache(Path.Combine(cache, digest + ".lock"))) {
                            if (Directory.Exists(folder)) {
                                RejectLink(folder);
                                if (Healthy(folder, manifest)) return folder;
                                // Keep unexpected data for diagnosis, and never recursively remove
                                // a cache that an operator may have modified or that is still in use.
                                Directory.Move(folder, folder + ".invalid." + Guid.NewGuid().ToString("N"));
                            }
                            string stage = Path.Combine(cache, digest + ".part." + Guid.NewGuid().ToString("N"));
                            EnsureDirectory(stage);
                            try {
                                foreach (var entry in archive.Entries) {
                                    string target = Path.Combine(stage, entry.FullName.Replace('/', Path.DirectorySeparatorChar));
                                    EnsureDirectory(Path.GetDirectoryName(target));
                                    using (var output = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                                        CopyEntry(entry, output);
                                }
                                if (!Healthy(stage, manifest)) throw Invalid();
                                Directory.Move(stage, folder);
                            } finally {
                                if (Directory.Exists(stage)) RemoveStage(stage);
                            }
                            return folder;
                        }
                    }
                }
            }
        }

        private static Dictionary<string, string> ReadManifest(ZipArchive archive) {
            if (archive.Entries.Count < 2 || archive.Entries.Count > 8192) throw Invalid();
            var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            long total = 0;
            ZipArchiveEntry index = null;
            foreach (var entry in archive.Entries) {
                string name = entry.FullName;
                if (!SafePath.IsMatch(name) || name.Length > 240 || !names.Add(name)) throw Invalid();
                foreach (string part in name.Split('/'))
                    if (part.Length == 0 || part.EndsWith(".", StringComparison.Ordinal) ||
                        part.EndsWith(" ", StringComparison.Ordinal) || Device.IsMatch(part)) throw Invalid();
                int kind = (entry.ExternalAttributes >> 16) & 0xf000;
                if ((kind != 0 && kind != 0x8000) || (entry.ExternalAttributes & (int)FileAttributes.ReparsePoint) != 0 ||
                    entry.Length < 0 || entry.Length > PayloadLimit || (total += entry.Length) > PayloadLimit) throw Invalid();
                if (name == ManifestName) index = entry;
            }
            if (index == null || index.Length > 1024 * 1024) throw Invalid();
            string[] required = {"syfra.exe", "runtime/node/node.exe", "bundle/dist/index.html", "bundle/bridges.mjs", "terminal/desktop-terminal.mjs"};
            foreach (string name in required) if (!names.Contains(name)) throw Invalid();
            var hashes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            using (var content = new MemoryStream()) {
                CopyEntry(index, content);
                content.Position = 0;
                hashes.Add(ManifestName, Digest(content));
                content.Position = 0;
                using (var lines = new StreamReader(content, new UTF8Encoding(false, true))) {
                    string line;
                    while ((line = lines.ReadLine()) != null) {
                        if (line.Length < 67 || line.Substring(64, 2) != "  ") throw Invalid();
                        string sha = line.Substring(0, 64), name = line.Substring(66);
                        if (!Regex.IsMatch(sha, @"\A[0-9a-f]{64}\z") || !names.Contains(name) || hashes.ContainsKey(name)) throw Invalid();
                        hashes.Add(name, sha);
                    }
                }
            }
            if (hashes.Count != names.Count) throw Invalid();
            return hashes;
        }

        private static void CopyEntry(ZipArchiveEntry entry, Stream destination) {
            byte[] buffer = new byte[65536];
            long remaining = entry.Length;
            using (var source = entry.Open()) {
                while (remaining != 0) {
                    int n = source.Read(buffer, 0, (int)Math.Min(remaining, buffer.Length));
                    if (n <= 0) throw Invalid();
                    destination.Write(buffer, 0, n);
                    remaining -= n;
                }
                if (source.ReadByte() != -1) throw Invalid();
            }
        }

        private static void RejectLink(string path) {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("Remova o redirecionamento da pasta do cache portátil do syfra.");
        }
        private static void EnsureDirectory(string path) {
            string parent = Path.GetDirectoryName(path);
            if (parent != null) EnsureDirectory(parent);
            if (!Directory.Exists(path)) Directory.CreateDirectory(path);
            RejectLink(path);
        }
        private static FileStream LockCache(string path) {
            var timer = Stopwatch.StartNew();
            while (true) {
                if (File.Exists(path)) RejectLink(path);
                try { return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
                catch (IOException) {
                    if (timer.Elapsed.TotalSeconds > 45) throw;
                    Thread.Sleep(100);
                }
            }
        }

        private static bool Healthy(string root, Dictionary<string, string> manifest) {
            var allowedFolders = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string name in manifest.Keys)
                for (int end = name.IndexOf('/'); end != -1; end = name.IndexOf('/', end + 1))
                    allowedFolders.Add(name.Substring(0, end));
            var visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var folders = new Stack<string>();
            folders.Push(root);
            while (folders.Count > 0) {
                string folder = folders.Pop();
                foreach (string item in Directory.EnumerateFileSystemEntries(folder)) {
                    FileAttributes attrs = File.GetAttributes(item);
                    if ((attrs & FileAttributes.ReparsePoint) != 0) return false;
                    string name = item.Substring(root.Length + 1).Replace(Path.DirectorySeparatorChar, '/');
                    if ((attrs & FileAttributes.Directory) != 0) {
                        if (!allowedFolders.Contains(name)) return false;
                        folders.Push(item);
                        continue;
                    }
                    string expected;
                    if (!manifest.TryGetValue(name, out expected) || !visited.Add(name)) return false;
                    using (var input = new FileStream(item, FileMode.Open, FileAccess.Read, FileShare.Read))
                        if (Digest(input) != expected) return false;
                }
            }
            return visited.Count == manifest.Count;
        }
        private static void RemoveStage(string path) {
            RejectLink(path);
            foreach (string item in Directory.EnumerateFileSystemEntries(path)) {
                var attrs = File.GetAttributes(item);
                if ((attrs & FileAttributes.Directory) != 0 && (attrs & FileAttributes.ReparsePoint) == 0) RemoveStage(item);
                else if ((attrs & FileAttributes.Directory) != 0) Directory.Delete(item);
                else File.Delete(item);
            }
            Directory.Delete(path);
        }
    }
}
