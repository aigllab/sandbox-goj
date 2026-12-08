# examples/service_info.py
"""服务信息：版本、配置与健康检查。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    version = client.get_version()
    config = client.get_config()
    healthy = client.check_health()
    print("版本:", version)
    print("配置:", config)
    print("健康:", healthy)
    return {"version": version, "config": config, "healthy": healthy}


if __name__ == "__main__":
    main()
