#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import logging
import socket
import time
import schedule
import os
from typing import Dict, Optional
from logging.handlers import TimedRotatingFileHandler
from alibabacloud_alidns20150109.client import Client as AlidnsClient
from alibabacloud_alidns20150109 import models as alidns_models
from alibabacloud_tea_openapi import models as open_api_models
from alibabacloud_tea_util import models as util_models


class IPv6DNSUpdater:
    def __init__(self, config_file: str = 'config.json'):
        """初始化IPv6 DNS更新器"""
        self.config_file = config_file
        self.config = self.load_config()
        self.logger = self.setup_logger()
        self.client = self.create_alidns_client()
        self.last_ipv6_addresses = {}  # 存储上次的IPv6地址

    def load_config(self) -> Dict:
        """加载配置文件"""
        try:
            with open(self.config_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            self._create_default_config()
            raise Exception(f"配置文件 {self.config_file} 不存在，请先配置")
        except json.JSONDecodeError as e:
            raise Exception(f"配置文件格式错误: {e}")

    def _create_default_config(self):
        """创建默认配置文件"""
        default_config = {
            "aliyun": {
                "access_key_id": "your_access_key_id",
                "access_key_secret": "your_access_key_secret",
                "region_id": "cn-hangzhou"
            },
            "ipv6_config": [
                {
                    "suffix": "aaaa:bbbb:cccc:dddd",
                    "domain": "xxxxx.com",
                    "rr": "ip1"
                }
            ],
            "log_level": "INFO"
        }
        with open(self.config_file, 'w', encoding='utf-8') as f:
            json.dump(default_config, f, indent=4, ensure_ascii=False)

    def setup_logger(self) -> logging.Logger:
        """设置日志"""
        logger = logging.getLogger('IPv6DNSUpdater')
        logger.setLevel(getattr(logging, self.config.get('log_level', 'INFO')))

        # 创建控制台处理器
        console_handler = logging.StreamHandler()
        console_handler.setLevel(getattr(logging, self.config.get('log_level', 'INFO')))

        # 创建按天拆分的文件处理器
        if not os.path.exists('logs'):
            os.makedirs('logs')

        log_file = 'logs/ipv6_dns_updater.log'
        file_handler = TimedRotatingFileHandler(
            filename=log_file,
            when='midnight',  # 每天 midnight 拆分
            interval=1,  # 间隔1天
            backupCount=7,  # 保留7天
            encoding='utf-8'
        )

        # 设置文件名格式：ipv6_dns_updater.log.YYYY-MM-DD
        file_handler.suffix = '%Y-%m-%d'

        # 设置日志级别
        file_handler.setLevel(getattr(logging, self.config.get('log_level', 'INFO')))

        # 创建格式器
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        )
        console_handler.setFormatter(formatter)
        file_handler.setFormatter(formatter)

        # 添加处理器
        logger.addHandler(console_handler)
        logger.addHandler(file_handler)

        return logger

    def create_alidns_client(self) -> AlidnsClient:
        """创建阿里云DNS客户端"""
        config = open_api_models.Config(
            access_key_id=self.config['aliyun']['access_key_id'],
            access_key_secret=self.config['aliyun']['access_key_secret'],
            region_id=self.config['aliyun']['region_id']
        )
        return AlidnsClient(config)

    def get_local_ipv6_prefix(self) -> Optional[str]:
        """获取本机IPv6地址前缀（前4段）"""
        try:
            # 获取所有网络接口的地址信息
            addresses = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6)

            for addr_info in addresses:
                addr = addr_info[4][0]
                # 跳过本地回环地址
                if addr.startswith('::1') or addr.startswith('fe80'):
                    continue

                # 分割IPv6地址并获取前4段
                segments = addr.split(':')
                if len(segments) >= 4:
                    prefix = ':'.join(segments[:4])
                    self.logger.info(f"获取到本机IPv6前缀: {prefix}")
                    return prefix

            # 如果上面的方法没有找到，尝试其他方法
            import subprocess
            try:
                # Windows系统
                result = subprocess.run(['ipconfig'], capture_output=True, text=True, timeout=10)
                lines = result.stdout.split('\n')
                for line in lines:
                    if 'IPv6 Address' in line and not 'fe80' in line:
                        ipv6_addr = line.split(':')[-1].strip()
                        segments = ipv6_addr.split(':')
                        if len(segments) >= 4:
                            prefix = ':'.join(segments[:4])
                            self.logger.info(f"通过ipconfig获取到IPv6前缀: {prefix}")
                            return prefix
            except:
                pass

            # Linux/Unix系统
            try:
                result = subprocess.run(['ip', '-6', 'addr'], capture_output=True, text=True, timeout=10)
                lines = result.stdout.split('\n')
                for line in lines:
                    if 'inet6' in line and not ('fe80' in line or '::1' in line):
                        ipv6_addr = line.split()[1].split('/')[0]
                        segments = ipv6_addr.split(':')
                        if len(segments) >= 4:
                            prefix = ':'.join(segments[:4])
                            self.logger.info(f"通过ip命令获取到IPv6前缀: {prefix}")
                            return prefix
            except:
                pass

        except Exception as e:
            self.logger.error(f"获取本机IPv6地址失败: {e}")

        self.logger.warning("未找到有效的IPv6地址")
        return None

    def get_domain_ipv6_record(self, domain: str, rr: str) -> Optional[str]:
        """获取域名当前的IPv6解析记录"""
        try:
            request = alidns_models.DescribeDomainRecordsRequest(
                domain_name=domain,
                rrkey_word=rr,
                type='AAAA'
            )

            runtime = util_models.RuntimeOptions()
            response = self.client.describe_domain_records_with_options(request, runtime)

            if response.body.domain_records and response.body.domain_records.record:
                records = response.body.domain_records.record
                for record in records:
                    if record.rr == rr and record.type == 'AAAA':
                        self.logger.info(f"域名 {rr}.{domain} 当前IPv6记录: {record.value}")
                        return record.value

            self.logger.info(f"域名 {rr}.{domain} 没有找到IPv6记录")
            return None

        except Exception as e:
            self.logger.error(f"获取域名 {rr}.{domain} IPv6记录失败: {e}")
            return None

    def update_domain_ipv6_record(self, domain: str, rr: str, ipv6_address: str) -> bool:
        """更新域名的IPv6解析记录"""
        try:
            # 先查找现有的记录ID
            request = alidns_models.DescribeDomainRecordsRequest(
                domain_name=domain,
                rrkey_word=rr,
                type='AAAA'
            )

            runtime = util_models.RuntimeOptions()
            response = self.client.describe_domain_records_with_options(request, runtime)

            record_id = None
            if response.body.domain_records and response.body.domain_records.record:
                records = response.body.domain_records.record
                for record in records:
                    if record.rr == rr and record.type == 'AAAA':
                        record_id = record.record_id
                        break

            if record_id:
                # 更新现有记录
                update_request = alidns_models.UpdateDomainRecordRequest(
                    record_id=record_id,
                    rr=rr,
                    type='AAAA',
                    value=ipv6_address
                )
                self.client.update_domain_record_with_options(update_request, runtime)
                self.logger.info(f"成功更新域名 {rr}.{domain} 的IPv6记录为: {ipv6_address}")
            else:
                # 添加新记录
                add_request = alidns_models.AddDomainRecordRequest(
                    domain_name=domain,
                    rr=rr,
                    type='AAAA',
                    value=ipv6_address
                )
                self.client.add_domain_record_with_options(add_request, runtime)
                self.logger.info(f"成功添加域名 {rr}.{domain} 的IPv6记录: {ipv6_address}")

            return True

        except Exception as e:
            self.logger.error(f"更新域名 {rr}.{domain} IPv6记录失败: {e}")
            return False

    def update_all_domains(self):
        """更新所有配置的域名"""
        self.logger.info("开始执行IPv6 DNS更新任务")

        # 获取本机IPv6前缀
        prefix = self.get_local_ipv6_prefix()
        if not prefix:
            self.logger.warning("未获取到本机IPv6前缀，跳过本次更新")
            return

        self.logger.info(f"使用IPv6前缀: {prefix}")

        # 遍历所有配置
        for config_item in self.config['ipv6_config']:
            suffix = config_item['suffix']
            domain = config_item['domain']
            rr = config_item['rr']

            # 组装完整IPv6地址
            full_ipv6 = f"{prefix}:{suffix}"
            self.logger.info(f"组装IPv6地址: {full_ipv6} (域名: {rr}.{domain})")

            # 获取当前域名的IPv6记录
            current_record = self.get_domain_ipv6_record(domain, rr)

            # 检查是否需要更新
            if current_record == full_ipv6:
                self.logger.info(f"域名 {rr}.{domain} 的IPv6地址未发生变化，无需更新")
                continue

            # 检查与上次执行的地址是否相同
            last_address = self.last_ipv6_addresses.get(rr + "." + domain)
            if last_address == full_ipv6:
                self.logger.info(f"域名 {rr}.{domain} 的IPv6地址与上次执行相同，无需更新")
                continue

            # 执行更新
            if self.update_domain_ipv6_record(domain, rr, full_ipv6):
                # 更新成功后记录当前地址
                self.last_ipv6_addresses[domain] = rr + "." + full_ipv6
                self.logger.info(f"域名 {rr}.{domain} 更新成功")
            else:
                self.logger.error(f"域名 {rr}.{domain} 更新失败")

        self.logger.info("IPv6 DNS更新任务执行完成")

    def run_once(self):
        """执行一次更新"""
        try:
            self.update_all_domains()
        except Exception as e:
            self.logger.error(f"执行更新时发生错误: {e}")

    def start_scheduler(self):
        """启动定时任务"""
        self.logger.info("启动定时任务调度器，每10分钟执行一次")

        # 首次运行前先获取当前的DNS记录
        self.logger.info("首次运行，先获取当前DNS记录")
        self.run_once()

        # 设置定时任务
        schedule.every(10).minutes.do(self.run_once)
        # schedule.every(10).seconds.do(self.run_once)

        # 保持程序运行
        try:
            while True:
                schedule.run_pending()
                time.sleep(1)
        except KeyboardInterrupt:
            self.logger.info("程序被用户中断")
        except Exception as e:
            self.logger.error(f"定时任务执行出错: {e}")


def main():
    """主函数"""
    try:
        updater = IPv6DNSUpdater()

        # 如果需要后台运行定时任务，使用以下代码
        # print("IPv6 DNS更新器")
        # print("1. 立即执行一次更新")
        # print("2. 启动定时任务（每10分钟）")
        # print("请选择操作 (1/2): ", end="")

        # choice = input().strip()

        choice = '2'

        if choice == '1':
            updater.run_once()
        elif choice == '2':
            updater.start_scheduler()
        else:
            print("无效选择")

    except Exception as e:
        print(f"程序启动失败: {e}")


if __name__ == "__main__":
    main()
