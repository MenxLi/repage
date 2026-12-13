# Re-Page

聊天框可以退休了。  
让 AI 在一整张网页里自己做交互页面。  

介绍视频：[bilibili/BV1ciCCzSE7z](https://www.bilibili.com/video/BV1ciCCzSE7z/)

```bash
pip install xun-agent==1.6.0

# 配置openai 兼容 LLM API
export XUN_OPENAI_BASE_URL=...
export XUN_OPENAI_API_KEY=...
export XUN_OPENAI_MODEL=...

# 跳过确认（开启是安全的）
export XUN_AUTO_CONFIRM=1

# 启动！
python run.py
```
然后浏览器打开 http://127.0.0.1:18900

<details>
<summary> 觉得工具不够用？ </summary>

本软件harness使用 [xun-agent](https://github.com/MenxLi/xun)开发，
支持python脚本拓展。  
一个文件就能注册自己的工具和钩子，
详见 [xun/extensions](https://github.com/MenxLi/xun/tree/main/extensions)。
</details>
