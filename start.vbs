Option Explicit
Dim fs, shell, base, program
Set fs = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
base = fs.GetParentFolderName(WScript.ScriptFullName)
program = fs.BuildPath(base, "AFK-Zen.exe")
If Not fs.FileExists(program) Then
  MsgBox "Extract the entire ZIP before starting.", 48, "AFK-Zen"
  WScript.Quit 1
End If
shell.CurrentDirectory = base
shell.Run Chr(34) & program & Chr(34) & " gui", 0, False
