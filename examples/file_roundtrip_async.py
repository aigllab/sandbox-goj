# examples/file_roundtrip_async.py
"""文件缓存完整闭环（异步）：上传、列表、下载、删除。"""

import asyncio

from sandbox_goj import GoJudgeClient


async def main():
    client = GoJudgeClient()
    file_id = await client.a_upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", await client.a_list_files())
    content = await client.a_download_file(file_id)
    print("下载内容:", content)
    await client.a_delete_file(file_id)
    after_delete = await client.a_list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    asyncio.run(main())
