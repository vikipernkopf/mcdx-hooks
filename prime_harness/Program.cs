// Opens a worksheet in Mathcad Prime through the automation API, recalculates it,
// saves a copy and closes it. Prints one JSON line:
//   {"loaded":bool,"saved":bool,"error":string|null,"stage":string}
//
// Also reloads an already-open worksheet from disk:
//   PrimeCheck reload <path.mcdx> [force]
// closes the open copy (discarding unsaved changes only with "force") and opens
// the file again. Prints one JSON line:
//   {"reloaded":bool,"was_open":bool,"modified":bool,"error":string|null,"stage":string}
using System;
using System.IO;
using System.Reflection;
using System.Text.Json;
using Ptc.MathcadPrime.Automation;

static class Program
{
    static int Main(string[] args)
    {
        // The automation assembly lives in Prime's install dir, not next to us.
        string primeDir = Environment.GetEnvironmentVariable("MCDX_PRIME_DIR")
            ?? @"C:\Program Files\PTC\Mathcad Prime 12.0.0.1";
        AppDomain.CurrentDomain.AssemblyResolve += (_, e) =>
        {
            var p = Path.Combine(primeDir, new AssemblyName(e.Name).Name + ".dll");
            return File.Exists(p) ? Assembly.LoadFrom(p) : null;
        };
        if (args.Length >= 2 && args[0] == "reload")
        {
            bool force = args.Length > 2 && args[2] == "force";
            return Reload(Path.GetFullPath(args[1]), force);
        }
        if (args.Length != 2)
        {
            Console.Error.WriteLine("usage: PrimeCheck <in.mcdx> <out.mcdx>");
            Console.Error.WriteLine("       PrimeCheck reload <path.mcdx> [force]");
            return 2;
        }
        return Run(Path.GetFullPath(args[0]), Path.GetFullPath(args[1]));
    }

    static int Run(string input, string output)
    {
        string stage = "connect";
        bool loaded = false, saved = false;
        string? error = null;
        try
        {
            var app = new ApplicationCreator();
            stage = "open";
            var ws = app.Open(input);
            if (ws == null)
                throw new InvalidDataException("Prime could not open the file (Open returned null)");
            loaded = true;
            stage = "synchronize";
            ws.Synchronize();
            stage = "save";
            ws.SaveAs(output);
            saved = File.Exists(output);
            stage = "close";
            ((IMathcadPrimeWorksheet2)ws).Close(SaveOption.spDiscardChanges);
            stage = "done";
        }
        catch (Exception ex)
        {
            error = $"{ex.GetType().Name}: {ex.Message}";
        }
        Console.WriteLine(JsonSerializer.Serialize(new { loaded, saved, error, stage }));
        return error == null ? 0 : 1;
    }

    static string NormalizePath(string path)
    {
        return path.Trim().TrimEnd('\\', '/').Replace('/', '\\').ToLowerInvariant();
    }

    static int Reload(string input, bool force)
    {
        string stage = "connect";
        bool reloaded = false, wasOpen = false, modified = false;
        string? error = null;
        try
        {
            var app = new ApplicationCreator();
            stage = "find";
            string target = NormalizePath(input);
            IMathcadPrimeWorksheet3? existing = null;
            var sheets = app.Worksheets;
            for (int i = 1; i <= sheets.Count; i++)
            {
                var candidate = sheets.Item(i) as IMathcadPrimeWorksheet3;
                if (candidate == null) continue;
                string? path = null;
                try { path = candidate.WorksheetDisplayedFilePath; } catch { }
                if (string.IsNullOrEmpty(path))
                {
                    try { path = candidate.FullName; } catch { }
                }
                if (!string.IsNullOrEmpty(path) && NormalizePath(path!) == target)
                {
                    existing = candidate;
                    break;
                }
            }
            if (existing != null)
            {
                wasOpen = true;
                try { modified = existing.Modified; } catch { modified = false; }
                if (modified && !force)
                {
                    stage = "modified";
                    error = "worksheet has unsaved changes; save them in Mathcad first or reload with force to discard them";
                }
                else
                {
                    stage = "close";
                    existing.Close(SaveOption.spDiscardChanges);
                }
            }
            if (error == null)
            {
                stage = "open";
                var ws = app.Open(input);
                if (ws == null)
                    throw new InvalidDataException("Prime could not open the file (Open returned null)");
                try { ((IMathcadPrimeWorksheet2)ws).Activate(); } catch { }
                reloaded = true;
                stage = "done";
            }
        }
        catch (Exception ex)
        {
            error = $"{ex.GetType().Name}: {ex.Message}";
        }
        Console.WriteLine(JsonSerializer.Serialize(new { reloaded, was_open = wasOpen, modified, error, stage }));
        return error == null ? 0 : 1;
    }
}
