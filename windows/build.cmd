@echo off
rem Builds "The Line.exe" in the repository root with the C# compiler that ships with Windows.
rem No installs. The exe is build output and is not committed.
rem The assembly version comes from VERSION = "x.y.z" in server.py (as x.y.z.0), through a generated one-line
rem source file in %TEMP% that is deleted again after the build.
rem
rem   build.cmd                     the exe without Python inside (it uses py -3 / python_path / python.exe as before)
rem   build.cmd --python <folder>   also packs <folder> (the extracted Windows "embeddable package" of Python) into the
rem                                 exe as python\, so the installed exe runs on a PC without Python. pack.ps1 checks the
rem                                 signatures first and writes the packed ._pth (see pack.ps1); <folder> is only read.
setlocal
set "PYDIR="
if "%~1"=="" goto :args_done
if /i not "%~1"=="--python" goto :badargs
if "%~2"=="" goto :badargs
if not "%~3"=="" goto :badargs
set "PYDIR=%~f2"
if "%PYDIR:~-1%"=="\" set "PYDIR=%PYDIR:~0,-1%"
if not exist "%PYDIR%\python.exe" goto :nopy
:args_done
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo csc.exe from .NET Framework 4 was not found.
  exit /b 1
)
set "HERE=%~dp0"
for %%I in ("%~dp0..") do set "ROOT=%%~fI"

set "VER="
for /f tokens^=2^ delims^=^" %%V in ('findstr /b /c:"VERSION = " "%ROOT%\server.py"') do if not defined VER set "VER=%%V"
if not defined VER goto :nover
echo %VER%| findstr /r /x "[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*" >nul
if errorlevel 1 goto :nover

set "VERCS=%TEMP%\TheLine_version_%RANDOM%%RANDOM%.cs"
> "%VERCS%" echo [assembly: System.Reflection.AssemblyVersion("%VER%.0")]
if not exist "%VERCS%" (
  echo Could not write the version file in %TEMP%.
  exit /b 1
)
rem The program files go into the exe as one zip (windows\pack.ps1, PowerShell and .NET that ship with Windows), so
rem the exe alone is the whole app: started away from a clone it installs them (see README, "One downloadable exe").
set "ZIP=%TEMP%\TheLine_app_%RANDOM%%RANDOM%.zip"
set "PYARG="
if defined PYDIR set PYARG=-Python "%PYDIR%"
"%WINDIR%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%HERE%pack.ps1" -Root "%ROOT%" -Zip "%ZIP%" -Version "%VER%" %PYARG%
if errorlevel 1 (
  del /q "%VERCS%" "%ZIP%" >nul 2>&1
  echo Build failed: the program files could not be packed.
  exit /b 1
)
"%CSC%" /nologo /target:winexe /optimize+ /warn:4 /out:"%ROOT%\The Line.exe" /win32icon:"%HERE%theline.ico" /resource:"%ZIP%",TheLine.app.zip /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll /r:System.IO.Compression.dll "%HERE%TheLine.cs" "%VERCS%"
set "RC=%ERRORLEVEL%"
del /q "%VERCS%" "%ZIP%" >nul 2>&1
if not "%RC%"=="0" (
  echo Build failed.
  exit /b 1
)
echo Built "%ROOT%\The Line.exe" version %VER%.0
if not exist "%ROOT%\dist" mkdir "%ROOT%\dist"
copy /y "%ROOT%\The Line.exe" "%ROOT%\dist\The Line %VER%.exe" >nul
if errorlevel 1 (
  echo Build failed: "%ROOT%\dist\The Line %VER%.exe" could not be written.
  exit /b 1
)
echo Wrote "%ROOT%\dist\The Line %VER%.exe" (the one file to download)
if defined PYDIR echo It carries the Python from "%PYDIR%" as python\ in the installed program folder.
exit /b 0

:badargs
echo Usage: build.cmd [--python ^<folder with python.exe^>]
exit /b 1

:nopy
echo Build failed: there is no python.exe in "%PYDIR%".
exit /b 1

:nover
echo Build failed: no VERSION = "x.y.z" line was found in "%ROOT%\server.py".
exit /b 1
