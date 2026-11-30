' Windowless launcher for the ZerrKit desktop GUI (Windows).
'
' Double-clicking a .bat always opens a console/terminal window; this script
' starts the batch hidden (window style 0) and exits immediately, so only the
' Tkinter GUI window appears. Arguments are forwarded, e.g.:
'   run_gui.vbs --host 127.0.0.1 --port 9000
Option Explicit

Dim shell, fso, root, args, arg, command
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root = fso.GetParentFolderName(WScript.ScriptFullName)
args = ""
For Each arg In WScript.Arguments
    args = args & " " & Chr(34) & Replace(arg, Chr(34), Chr(34) & Chr(34)) & Chr(34)
Next

command = Chr(34) & root & "\run_gui.bat" & Chr(34) & args
shell.Run command, 0, False
