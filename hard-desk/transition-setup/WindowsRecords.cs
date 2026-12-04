using System;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using System.Collections.Generic;

internal static class WindowsRecords
{
    private static readonly byte[] Direct = Encoding.ASCII.GetBytes("CRM-DPAPI-1\n");
    private static readonly byte[] Envelope = Encoding.ASCII.GetBytes("CRM-DPAPI-AES-1\n");
    private static readonly byte[] Electron = Encoding.ASCII.GetBytes("CRM-ELECTRON-1\n");
    private static readonly byte[] Chromium = Encoding.ASCII.GetBytes("v10");
    private static readonly byte[] WrappedKey = Encoding.ASCII.GetBytes("DPAPI");

    internal static byte[] Read(string file, string profile, int maximum)
    {
        if (new FileInfo(file).Length > maximum) throw new InvalidDataException();
        byte[] bytes = File.ReadAllBytes(file);
        if (bytes.Length > maximum) throw new InvalidDataException();
        if (Starts(bytes, Direct)) return Unprotect(Slice(bytes, Direct.Length, bytes.Length));
        if (Starts(bytes, Envelope))
        {
            int offset = Envelope.Length + 4;
            if (bytes.Length < offset) throw new InvalidDataException();
            int size = (bytes[offset - 4] << 24) | (bytes[offset - 3] << 16) | (bytes[offset - 2] << 8) | bytes[offset - 1];
            if (size < 32 || size > 2048 || bytes.Length < offset + size + 28) throw new InvalidDataException();
            int nonce = offset + size, payload = nonce + 12;
            return OpenAes(Unprotect(Slice(bytes, offset, nonce)), bytes, nonce, payload, Slice(bytes, 0, payload));
        }
        if (Starts(bytes, Electron)) bytes = Slice(bytes, Electron.Length, bytes.Length);
        if (!Starts(bytes, Chromium)) return Unprotect(bytes);
        string localState = Path.Combine(profile, "Local State");
        TransitionGate.CheckPath(localState);
        if (new FileInfo(localState).Length > 4 * 1024 * 1024) throw new InvalidDataException();
        var state = TransitionGate.Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(localState));
        var crypt = (Dictionary<string, object>)state["os_crypt"];
        byte[] key = Convert.FromBase64String((string)crypt["encrypted_key"]);
        if (!Starts(key, WrappedKey)) throw new InvalidDataException();
        return OpenAes(Unprotect(Slice(key, WrappedKey.Length, key.Length)), bytes, Chromium.Length, Chromium.Length + 12, null);
    }

    private static byte[] Unprotect(byte[] bytes)
    {
        return ProtectedData.Unprotect(bytes, null, DataProtectionScope.CurrentUser);
    }

    private static bool Starts(byte[] bytes, byte[] prefix)
    {
        return prefix.SequenceEqual(bytes.Take(prefix.Length));
    }

    private static byte[] Slice(byte[] bytes, int start, int end)
    {
        var result = new byte[end - start];
        Buffer.BlockCopy(bytes, start, result, 0, result.Length);
        return result;
    }

    private static byte[] OpenAes(byte[] key, byte[] bytes, int nonce, int payload, byte[] aad)
    {
        IntPtr algorithm = IntPtr.Zero, imported = IntPtr.Zero;
        var pins = new List<GCHandle>();
        var blob = new byte[44];
        try
        {
            if (key.Length != 32 || bytes.Length < payload + 16) throw new InvalidDataException();
            Buffer.BlockCopy(new byte[] { 0x4b, 0x44, 0x42, 0x4d, 1, 0, 0, 0, 32, 0, 0, 0 }, 0, blob, 0, 12);
            Buffer.BlockCopy(key, 0, blob, 12, key.Length);
            Check(BCryptOpenAlgorithmProvider(out algorithm, "AES", null, 0));
            byte[] mode = Encoding.Unicode.GetBytes("ChainingModeGCM\0");
            Check(BCryptSetProperty(algorithm, "ChainingMode", mode, mode.Length, 0));
            Check(BCryptImportKey(algorithm, IntPtr.Zero, "KeyDataBlob", out imported, IntPtr.Zero, 0, blob, blob.Length, 0));
            var auth = new AuthInfo();
            auth.Size = Marshal.SizeOf(typeof(AuthInfo));
            auth.Version = 1;
            auth.Nonce = Pin(Slice(bytes, nonce, payload), pins);
            auth.NonceSize = 12;
            auth.Aad = Pin(aad, pins);
            auth.AadSize = aad == null ? 0 : aad.Length;
            auth.Tag = Pin(Slice(bytes, bytes.Length - 16, bytes.Length), pins);
            auth.TagSize = 16;
            byte[] ciphertext = Slice(bytes, payload, bytes.Length - 16);
            byte[] plaintext = new byte[ciphertext.Length];
            int written;
            Check(BCryptDecrypt(imported, ciphertext, ciphertext.Length, ref auth, IntPtr.Zero, 0, plaintext, plaintext.Length, out written, 0));
            if (written != plaintext.Length) throw new InvalidDataException();
            return plaintext;
        }
        finally
        {
            foreach (var pin in pins) pin.Free();
            if (imported != IntPtr.Zero) BCryptDestroyKey(imported);
            if (algorithm != IntPtr.Zero) BCryptCloseAlgorithmProvider(algorithm, 0);
            Array.Clear(key, 0, key.Length);
            Array.Clear(blob, 0, blob.Length);
        }
    }

    private static IntPtr Pin(byte[] bytes, List<GCHandle> pins)
    {
        if (bytes == null) return IntPtr.Zero;
        var handle = GCHandle.Alloc(bytes, GCHandleType.Pinned);
        pins.Add(handle);
        return handle.AddrOfPinnedObject();
    }

    private static void Check(int status) { if (status != 0) throw new CryptographicException(); }

    [StructLayout(LayoutKind.Sequential)]
    private struct AuthInfo
    {
        public int Size, Version;
        public IntPtr Nonce;
        public int NonceSize;
        public IntPtr Aad;
        public int AadSize;
        public IntPtr Tag;
        public int TagSize;
        public IntPtr Mac;
        public int MacSize, AadDone;
        public ulong DataDone;
        public int Flags;
    }

    [DllImport("bcrypt.dll", CharSet = CharSet.Unicode)]
    private static extern int BCryptOpenAlgorithmProvider(out IntPtr handle, string id, string implementation, int flags);
    [DllImport("bcrypt.dll", CharSet = CharSet.Unicode)]
    private static extern int BCryptSetProperty(IntPtr handle, string property, byte[] value, int size, int flags);
    [DllImport("bcrypt.dll", CharSet = CharSet.Unicode)]
    private static extern int BCryptImportKey(IntPtr provider, IntPtr importKey, string type, out IntPtr key,
        IntPtr keyObject, int keyObjectSize, byte[] bytes, int size, int flags);
    [DllImport("bcrypt.dll")]
    private static extern int BCryptDecrypt(IntPtr key, byte[] input, int inputSize, ref AuthInfo auth,
        IntPtr iv, int ivSize, byte[] output, int outputSize, out int written, int flags);
    [DllImport("bcrypt.dll")] private static extern int BCryptDestroyKey(IntPtr handle);
    [DllImport("bcrypt.dll")] private static extern int BCryptCloseAlgorithmProvider(IntPtr handle, int flags);
}
