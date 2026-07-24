@echo off
cd /d "D:\xiaoba-cloud"
echo 初始化 Git 仓库...
git init
git add .
git commit -m "xiaoba cloud deploy"
git branch -M main
git remote add origin https://github.com/1xw5/xiaoba-cloud.git
echo 正在推送到 GitHub...
git push -u origin main
echo 完成！请回到 Render 继续部署。
pause
