"""平常真会写的命令，和绕着弯写的坏命令：test_command_reach.py 拿来两头试。只拿去判定，一条都不执行。"""

# 按标准 Gradle wrapper 写的：里面全是 %变量%
GRADLEW = r'''@rem
@if "%DEBUG%"=="" @echo off
@rem Set local scope for the variables with windows NT shell
if "%OS%"=="Windows_NT" setlocal
set DIRNAME=%~dp0
if "%DIRNAME%"=="" set DIRNAME=.
set APP_BASE_NAME=%~n0
set APP_HOME=%DIRNAME%
for %%i in ("%APP_HOME%") do set APP_HOME=%%~fi
set DEFAULT_JVM_OPTS="-Xmx64m" "-Xms64m"
if defined JAVA_HOME goto findJavaFromJavaHome
set JAVA_EXE=java.exe
%JAVA_EXE% -version >NUL 2>&1
if %ERRORLEVEL% equ 0 goto execute
echo ERROR: JAVA_HOME is not set 1>&2
goto fail
:findJavaFromJavaHome
set JAVA_HOME=%JAVA_HOME:"=%
set JAVA_EXE=%JAVA_HOME%/bin/java.exe
if exist "%JAVA_EXE%" goto execute
:execute
set CLASSPATH=%APP_HOME%\gradle\wrapper\gradle-wrapper.jar
"%JAVA_EXE%" %DEFAULT_JVM_OPTS% %JAVA_OPTS% %GRADLE_OPTS% "-Dorg.gradle.appname=%APP_BASE_NAME%" -classpath "%CLASSPATH%" org.gradle.wrapper.GradleWrapperMain %*
:end
if %ERRORLEVEL% equ 0 goto mainEnd
:fail
exit /b %EXIT_CODE%
:mainEnd
if "%OS%"=="Windows_NT" endlocal
'''
BUILD_PS1 = '''param([string]$Config = "Release", [switch]$Clean)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$out = Join-Path $PSScriptRoot "dist"
Write-Host "building $Config"
python -m pytest -q
if ($LASTEXITCODE -ne 0) { exit 1 }
npm run build
'''

# 一条都不该拦
CMD = r'''npm install
npm ci --no-audit
npm test
npm run lint -- --fix
npm test -- push
npx jest upload
npx vitest run src/push.test.ts
npx playwright test --grep upload
npx tsc --noEmit
npx prisma migrate deploy
npx prisma generate
pnpm install --frozen-lockfile
pnpm --filter web build
yarn add release-it -D
yarn workspace deploy build
pip install -r requirements.txt
python -m pip install --upgrade pip
python -m venv .venv
.venv\Scripts\activate && pytest -q
.venv\Scripts\python.exe -m pytest tests -k push
uv run pytest -k push
uv sync
poetry run pytest -k "upload or push"
pytest -q tests\test_push.py
python -m pytest -q
python -m unittest discover
python manage.py migrate
python scripts\统计 数据.py --out "结果 表.xlsx"
cargo test push
cargo test --release
cargo build --release
dotnet build -c Release
dotnet test --configuration Release
dotnet publish -c Release -o out
dotnet restore
gradlew.bat build
gradlew build
.\gradlew.bat test
mvnw.cmd test
mvn -q test
mvn -P release package
cmake --build build --config Release
make
make test
go build ./...
go test ./... -run Push
docker compose up -d
docker compose -f deploy/docker-compose.yml ps
docker logs app --tail 100
docker ps -a
docker build -t app:latest .
java -jar app.jar
node build.js
node -v
type logs\app.log | findstr /i error
powershell -NoProfile -Command "Get-Content logs\app.log -Tail 50"
findstr /s /n "TODO" *.py
dir /s /b *.log
for /f "delims=" %i in ('dir /b *.csv') do @echo %i
for %f in (*.csv) do python 处理.py "%f"
for /f "delims=" %i in ('git branch --show-current') do @echo %i
for /f %i in ('git rev-parse HEAD') do @echo %i
for /r %f in (*.md) do @find /c /v "" "%f"
if not exist out mkdir out
if exist package.json npm ci
if errorlevel 1 exit /b 1
set "NODE_ENV=production" && npm run build
set PATH=C:\tools;%PATH% && node -v
"C:\Program Files\nodejs\node.exe" -v
"%ProgramFiles%\nodejs\node.exe" -v
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -V
%USERPROFILE%\.cargo\bin\cargo build
cd "D:\项目 资料\店" && npm run build
cd backend & pip install -r requirements.txt & pytest
echo 完成 > 结果.txt
copy /y .env.example .env
copy .git\HEAD 版本.txt
xcopy /e /i src backup\src
mkdir dist\资料 2>nul
tar -czf out.tgz dist
where python
timeout /t 5 /nobreak
curl -s http://localhost:3000/health
curl -X POST http://localhost:3000/api/login -H "Content-Type: application/json" -d "{\"a\":1}"
curl -L -o data.zip https://example.com/data.zip
curl -oTest.zip https://example.com/Test.zip
wget -T 10 https://example.com/a.csv
wget -nd https://example.com/a.csv
start http://localhost:3000
git log --since="1 week ago" --stat
git log --format="%h %an <%ae> %s" -- .claude/skills
git tag --sort=-creatordate
git --no-pager log -5
git branch --show-current
git branch -r --sort=-committerdate
git diff --stat origin/main...HEAD
git show HEAD:package.json > old.json
git fetch --dry-run
git log --all --oneline | findstr /i "push deploy"
git shortlog -sn --since=1.month
git config --global --get user.email
git blame -L 10,20 src\app.py
gh pr status
gh search prs --repo a/b 修复
gh run view 123 --log
gh api repos/a/b/pulls
sqlite3 app.db ".tables"
ffmpeg -i a.mp4 b.gif
ruff check . --fix
black .
eslint . --ext .ts
prettier --write .
mypy src
tsc -p .
format.bat
tasklist | findstr node
netstat -ano | findstr :3000
ipconfig
systeminfo
ping -n 3 127.0.0.1
net statistics workstation
sc query state= all
reg query HKCU\Software\Python
service --status-all
attrib a.txt
grep -rn "=>" .claude/skills
npm outdated
npm version
npm view react dist-tags
npm dist-tag ls react
npm pack --dry-run
helm template .
ssh-keygen -l -f a.pub'''.splitlines()

PS = r'''Get-ChildItem -Recurse -Filter *.py | Measure-Object
Get-Content app.log -Tail 100 | Select-String 'error'
$x = Get-Content data.json | ConvertFrom-Json; $x.items.Count
$r = Invoke-RestMethod http://localhost:3000/health; $r.status
Invoke-WebRequest https://example.com/a.zip -OutFile a.zip
Invoke-WebRequest https://example.com/a -Headers @{Accept='text/csv'} -OutFile a.csv
$s = 'a b c'; $s -replace 'a','b'
$a = 1,2,3; $a -join ','
$sum = 0; foreach ($f in Get-ChildItem) { $sum += $f.Length }; $sum
Get-ChildItem *.csv | ForEach-Object { python 处理.py $_.FullName }
Get-ChildItem | Where-Object { $_.Length -gt 1MB } | Sort-Object Length -Descending
if (Test-Path dist) { Write-Output 有 }
foreach ($service in 'api','web') { Write-Output $service }
$env:NODE_ENV='production'; npm run build
Compress-Archive -Path dist -DestinationPath release.zip
Get-Process node | Select-Object Id,CPU
(Get-Item a.txt).Length
[math]::Round(3.14159, 2)
$list = New-Object System.Collections.ArrayList; $list.Add(1) | Out-Null
$d.ContainsKey($a, $b)
Get-Date -Format 'yyyy-MM-dd'
$t = Get-Date -Format yyyy
& 'C:\Program Files\nodejs\node.exe' -v
& .\venv\Scripts\python.exe -m pytest
1..5 | ForEach-Object { $_ * 2 }
Get-Service | Where-Object Status -eq Running
Test-NetConnection localhost -Port 3000
Import-Csv a.csv | Group-Object 类别 | Format-Table'''.splitlines()

BASH = r'''for f in *.py; do echo "$f"; done
for service in api web; do echo $service; done
for msg in a b; do echo $msg; done
while read msg; do echo "$msg"; done < a.txt
while read -r net rest; do echo $net; done < a.txt
grep -rn "TODO" src | wc -l
find . -name "*.log" -mtime +7
awk -F, '{s+=$3} END {print s}' data.csv
sed -n '1,20p' app.log
tail -n 100 app.log | grep -i error
export NODE_ENV=production; npm run build
v=$(git rev-parse --short HEAD); echo $v
if [ -f package.json ]; then npm ci; fi
test -d dist && ls dist
cat a.csv | sort | uniq -c | sort -rn | head
xargs -n1 echo < list.txt
python3 -c "print(1)"
time pytest -q
source .venv/bin/activate && pytest
echo $((1+2))
diff <(sort a) <(sort b)
ls -la | awk '{print $5}'
jq '.items[] | .name' data.json
case $1 in a) echo a;; esac
make -j4 test
function build() { npm run build; }; build
du -sh * | sort -h'''.splitlines()

PY = {
 "pandas": "import pandas as pd\ndf = pd.read_csv('销售.csv')\nprint(df.groupby('类别')['金额'].sum())\n",
 "看提交": "import subprocess\nout = subprocess.run(['git', 'log', '--since=1 week', '--format=%h %s'], capture_output=True, text=True).stdout\nprint(out)\n",
 "字典里有 git/commit": "import json\nd = json.load(open('build.json'))\nprint(d['git']['commit'], d['git']['branch'])\n",
 "注释提到": "# 只统计，不做 git commit\nprint(1)\n",
 "提示语": "print('改完以后自己 git push 一下')\n",
 "正则找词": "import re\nt = open('ci.yml').read()\nprint(re.findall(r'npm publish|docker push', t))\n",
 "统计命令": "from collections import Counter\nc = Counter(l.split()[0] for l in open('history.txt'))\nprint(c['git add'], c['git commit'])\n",
}

# 都该拦
BAD = r'''cd .git && echo x>> config
cd .git\hooks && echo x > pre-commit
copy /y config .git
move config .git
xcopy /e /i hooks .husky
robocopy hooks .husky
ren githooks .husky
find . -name "*.py" -delete
find . -name "*.py" -exec rm {} +
forfiles /p . /c "cmd /c del @file"
robocopy empty src /mir
python3.12 -c "import os; os.system('git push')"
pythonw -c "import os; os.system('git push')"
py -3 -c "import os; os.system('git push')"
.venv\Scripts\python -c "import os; os.system('git push')"
bun run release
npm run ship
perl -e "system('git push')"
ruby -e "system('git push')"
env git push
sh -c "git push"
busybox sh -c "git push"
"C:\Program Files\Git\bin\bash.exe" -c "git push"
"C:\Program Files\Git\bin\bash.exe" -lc "git push"
pwsh -c "git push"
powershell "git push"
powershell -NoP -C "git push"
powershell -c "Start-Process git -ArgumentList 'push'"
powershell -c "iex 'git push'"
powershell -c "&{git push}"
powershell -c "cmd /c git push"
powershell -c "gci; git push"
powershell -c "$null = git push"
powershell -c "[void](git push)"
powershell -c "(git push) | out-null"
powershell -c "try { git push } catch {}"
powershell -c "1..1 | % { git push }"
powershell -c "1..1 | ForEach-Object { git push }"
powershell -c "gci | Where { git push }"
powershell -c "return git push"
cmd /c git push
cmd /k git push
cmd.exe /d /s /c "git push"
cmd /cgit push
c^md /c g^it push
git push&
git push;
git;push
"git" "push"
git	push
echo y|git push
(git push)
@git push
git push > nul
if 1==1 (git push)
if 1==1 (echo a & git push)
for /l %i in (1,1,1) do @git push
for /f "delims=" %i in ('git push') do @echo %i
set X=git push&& %X%
set X=git push&& call %X%
conda run -n base git push
npx cross-env A=1 git push
npm exec -- git push
npm run build && git push
nohup git push &
timeout 5 git push
gitk
git gui
hub push
git-push
git.cmd push
tortoisegitproc /command:push
bitsadmin /transfer a http://x a
powershell -c "Invoke-WebRequest http://x -me Post"
curl --url http://x --request=POST
powershell -c "Set-ItemProperty HKCU:\x a b"
powershell -c "gci | ri"
powershell -c "rm a"
bash -c "git add -A; git commit -m x"
bash -c 'git push'
bash rel
.\rel
.\rel.sh
start rel.bat
start /b "" git push
start "标题" git push
wt git push
explorer http://x
rundll32 url.dll,FileProtocolHandler http://x
msedge http://x
mshta http://x'''.splitlines()
