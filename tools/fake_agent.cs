// A stand-in agent for the live smoke test (tools/smoke.py setup --fake).
//
// Built twice, as claude.exe and codex.exe, because discovery knows an agent
// by its image name; the name is also the kind it plays. It spends nothing
// and keeps no conversation, so `up`, a named `restart`, `down` and capture
// can be run against it on a busy desktop without touching a real session.
//
// It quits on exactly the keys agents.py sends its kind. `smoke setup` writes
// them beside it as quit-keys.txt, one line per kind: the kind, then each
// keystroke, tab-separated - a character, `Enter`, or `Ctrl+<letter>`. Read
// rather than written in here, so a change to the quit keys cannot pass the
// smoke run while the real agents fail it. Text ending in Enter is a command:
// it quits when the line submitted, as edited, is that text and nothing else,
// so `/exit` typed behind a draft does not quit it, as it would not quit
// Claude Code. Anything else is a chord, typed within five seconds.
//
// Like both real agents it reads the console raw, so Ctrl+C arrives as a
// key: left to the console, it is a signal to every process attached, the
// tab's PowerShell loop included, which stops the loop that a restart relies
// on. It titles its tab the way a hand-opened Codex tab is titled
// ("<spinner> <dir> | <dir>"), which only a tab that does not suppress
// application titles will show.
//
// C# 5, for the compiler every Windows 10/11 machine carries
// (%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;

static class FakeAgent
{
    const double QuitWithinSeconds = 5;
    static string kind;
    static string[] quit;
    // The command line that quits, when the quit keys are text and Enter.
    static string quitLine;
    static readonly List<string> strokes = new List<string>();
    static readonly List<DateTime> times = new List<DateTime>();

    static int Main(string[] args)
    {
        string exe = Process.GetCurrentProcess().MainModule.FileName;
        kind = Path.GetFileNameWithoutExtension(exe).ToLowerInvariant();
        string rules = Path.Combine(Path.GetDirectoryName(exe), "quit-keys.txt");
        quit = QuitKeys(rules);
        if (quit == null)
        {
            Console.Error.WriteLine("[fake {0}] no quit keys for {0} in {1}: run `smoke.py setup`",
                                    kind, rules);
            return 2;
        }
        quitLine = CommandLine(quit);
        string dir = Path.GetFileName(Environment.CurrentDirectory.TrimEnd('\\'));
        Console.WriteLine("[fake {0}] pid {1} in {2}", kind,
                          Process.GetCurrentProcess().Id, Environment.CurrentDirectory);
        Console.WriteLine("[fake {0}] args: {1}", kind, string.Join(" ", args));
        Console.WriteLine("[fake {0}] quits on: {1}", kind, string.Join(" ", quit));
        if (Console.IsInputRedirected)
        {
            string piped;
            while ((piped = Console.ReadLine()) != null)
            {
                Console.WriteLine("[fake {0}] > {1}", kind, piped);
                if (Submitted(piped))
                    return Quit();
            }
            return 0;
        }
        Console.Title = "⠼ " + dir + " | " + dir;
        Console.TreatControlCAsInput = true;
        StringBuilder line = new StringBuilder();
        while (true)
        {
            ConsoleKeyInfo key = Console.ReadKey(true);
            string stroke = Stroke(key);
            if (stroke == "Enter")
            {
                Console.WriteLine();
                Console.WriteLine("[fake {0}] > {1}", kind, line);
                if (Submitted(line.ToString()))
                    return Quit();
                line.Clear();
            }
            else if (key.Key == ConsoleKey.Backspace)
            {
                if (line.Length > 0)
                {
                    line.Length--;
                    Console.Write("\b \b");
                }
            }
            else if (stroke.Length == 1)
            {
                line.Append(stroke);
                Console.Write(stroke);
            }
            else if (stroke.StartsWith("Ctrl+"))
            {
                Console.WriteLine();
                Console.WriteLine("[fake {0}] {1}", kind, stroke);
            }
            // Anything else - Esc, which teardown sends first to clear an
            // overlay - is neither shown nor kept in the line: echoed, the
            // terminal read "\x1b/e" as an escape sequence.
            if (quitLine == null && Pressed(stroke))
                return Quit();
        }
    }

    // The text of quit keys that are characters and then Enter, or null.
    static string CommandLine(string[] keys)
    {
        if (keys.Length < 2 || keys[keys.Length - 1] != "Enter")
            return null;
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < keys.Length - 1; i++)
        {
            if (keys[i].Length != 1)
                return null;
            text.Append(keys[i]);
        }
        return text.ToString();
    }

    // A line submitted with Enter; true when it is the quit command.
    static bool Submitted(string line)
    {
        return quitLine != null && line.Trim() == quitLine;
    }

    // This kind's quit keystrokes from `path`, or null when it has none.
    static string[] QuitKeys(string path)
    {
        if (!File.Exists(path))
            return null;
        foreach (string row in File.ReadAllLines(path))
        {
            string[] fields = row.Split('\t');
            if (fields.Length > 1 && fields[0] == kind)
            {
                string[] keys = new string[fields.Length - 1];
                Array.Copy(fields, 1, keys, 0, keys.Length);
                return keys;
            }
        }
        return null;
    }

    // A key in the notation quit-keys.txt uses.
    static string Stroke(ConsoleKeyInfo key)
    {
        if ((key.Modifiers & ConsoleModifiers.Control) != 0
            && key.Key >= ConsoleKey.A && key.Key <= ConsoleKey.Z)
            return "Ctrl+" + key.Key;
        if (key.Key == ConsoleKey.Enter)
            return "Enter";
        if (key.KeyChar >= ' ')
            return key.KeyChar.ToString();
        return key.Key.ToString();
    }

    // Records one keystroke; true when the last ones typed are the quit keys,
    // all within QuitWithinSeconds.
    static bool Pressed(string stroke)
    {
        strokes.Add(stroke);
        times.Add(DateTime.UtcNow);
        if (strokes.Count > 256)
        {
            strokes.RemoveRange(0, 128);
            times.RemoveRange(0, 128);
        }
        int start = strokes.Count - quit.Length;
        if (start < 0)
            return false;
        for (int i = 0; i < quit.Length; i++)
            if (strokes[start + i] != quit[i])
                return false;
        return (times[times.Count - 1] - times[start]).TotalSeconds <= QuitWithinSeconds;
    }

    static int Quit()
    {
        Console.WriteLine();
        Console.WriteLine("[fake {0}] quit", kind);
        return 0;
    }
}
