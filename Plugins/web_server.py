from aiohttp import web

async def web_server():
    async def handle(request):
        return web.Response(text="bot is running!")

    async def health(request):
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", handle)
    app.router.add_get("/health", health)
    app.router.add_head("/health", health)
    return app
