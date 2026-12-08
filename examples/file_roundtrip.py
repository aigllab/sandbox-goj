# examples/file_roundtrip.py
"""文件缓存完整闭环（同步）：上传、列表、下载、删除。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    file_id = client.upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", client.list_files())
    content = client.download_file(file_id)
    print("下载内容:", content)
    client.delete_file(file_id)
    after_delete = client.list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    main()
