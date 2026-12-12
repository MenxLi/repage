# Re-Page

聊天框可以退休了。你的 AI 在一整张网页里干活：
它把页面画给你看，你在这张页面上点、填、确认——你的每个动作，就是它读到的下一句话。

```bash
pip install xun-agent==1.6.0 fastapi uvicorn

# 配置openai 兼容 LLM API
export XUN_OPENAI_BASE_URL=...
export XUN_OPENAI_API_KEY=...
export XUN_OPENAI_MODEL=...

# 无人值守：跳过确认
export XUN_AUTO_CONFIRM=1

# 打开 http://127.0.0.1:18900
python run.py
```

<details>
<summary> 觉得工具不够用？ </summary>

一个文件就能注册自己的工具和钩子，
见 [xun/extensions](https://github.com/MenxLi/xun/tree/main/extensions)。
</details>
