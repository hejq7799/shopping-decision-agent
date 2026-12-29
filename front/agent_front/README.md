# 购物决策前端

Vue 3 + TypeScript + Vite。需要 Node.js 20.19+ 或 22.12+。

```bash
npm ci
npm run dev
```

后端默认 `http://127.0.0.1:8000`，开发服务器将 `/api` 和 `/health` 代理到该地址。可通过进程环境变量 `SHOPPING_API_TARGET` 覆盖。API 密钥只放后端配置，不使用 VITE_ 变量暴露给浏览器。

```bash
npm run build
```

完整使用说明见仓库根目录 README。
