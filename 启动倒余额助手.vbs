Set objShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
strDir = fso.GetParentFolderName(WScript.ScriptFullName)
objShell.CurrentDirectory = strDir

strPythonW = strDir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(strPythonW) Then
    objShell.Run """" & strPythonW & """ desktop_app.py", 0, False
Else
    objShell.Run "cmd /c start.bat", 1, False
End If
