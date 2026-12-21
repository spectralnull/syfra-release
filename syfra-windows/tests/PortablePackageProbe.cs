using System;

namespace SyfraDesktop {
    internal static class PortablePackageProbe {
        private static int Main(string[] args) {
            try {
                Console.WriteLine(PortablePackage.Prepare(args[0], args[1]) ?? "core");
                return 0;
            } catch (Exception error) {
                Console.Error.WriteLine(error.Message);
                return 1;
            }
        }
    }
}
