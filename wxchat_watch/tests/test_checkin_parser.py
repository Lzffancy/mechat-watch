import unittest

from wxchat_watch.checkin_parser import parse_messages


def msg(content: str, *, time="2026-01-11 21:00:00", sender="测试员", wxid="wxid_test", mid=1):
    return {"msg_key": str(mid), "server_id": mid, "type": "text", "time": time, "sender": sender,
            "sender_wxid": wxid, "content": content}


class CheckinParserTest(unittest.TestCase):
    def test_standard_template(self):
        text = ("1.1月11日 15km\n2.鞋：特步 2000\n3.平均步频：183\n4.平均心率：156\n5.平均配速：553\n"
                "6.累计爬升：94.5\n7.整体感觉：控步频跑，感觉舒服。")
        es = parse_messages([msg(text)])
        self.assertEqual(len(es), 1)
        e = es[0]
        self.assertEqual(e["run_date"], "2026-01-11")
        self.assertEqual(e["distance_km"], 15.0)
        self.assertEqual(e["avg_pace_sec"], 5 * 60 + 53)
        self.assertEqual(e["avg_hr"], 156)
        self.assertEqual(e["avg_cadence"], 183)
        self.assertEqual(e["elev_gain_m"], 94.5)
        self.assertEqual(e["shoe"], "特步 2000")
        self.assertEqual(e["training_type"], "未注明")
        self.assertIn("控步频跑", e["feeling"])

    def test_multi_day_and_alias_prefix(self):
        text = ("dengzhiyue0710:\n1 月 11 日 25km\n跑鞋：特步 260\n心率：152\n步频：190\n配速：514\n整体感觉：不错\n\n"
                "1 月 13 日 6km\n跑鞋：特步 260\n心率：130\n步频：181\n配速：624\n整体感觉：恢复跑")
        es = parse_messages([msg(text)])
        self.assertEqual([e["run_date"] for e in es], ["2026-01-11", "2026-01-13"])
        self.assertEqual([e["distance_km"] for e in es], [25.0, 6.0])
        self.assertEqual([e["avg_pace_sec"] for e in es], [314, 384])

    def test_shoe_model_not_distance_and_pace_formats(self):
        text = ("1. 1月11日 10㎞\n2. 鞋: 特步2000公里\n3. 平均步频：18\n4. 平均心率：157\n"
                "5. 平均配速：5分04秒\n6. 整体感觉：还行")
        es = parse_messages([msg(text)])
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0]["distance_km"], 10.0)   # 不把跑鞋型号 2000 当距离
        self.assertEqual(es[0]["avg_pace_sec"], 304)  # 5分04秒
        self.assertIsNone(es[0]["avg_cadence"])        # 18 超出 120–230，丢弃

    def test_multi_segment_header_sums_distance(self):
        text = ("1.5月16日 热身2km+间歇10km+慢跑3km\n2.鞋：飞马\n3.平均步频：180\n4.平均心率：160\n"
                "5.平均配速：5'30\"\n6.整体感觉：间歇课")
        es = parse_messages([msg(text)])
        self.assertEqual(es[0]["distance_km"], 15.0)
        self.assertEqual(es[0]["training_type"], "间歇跑")
        self.assertEqual(es[0]["avg_pace_sec"], 330)

    def test_non_run_and_noise_filtered(self):
        climb = "1. 1月12日 爬楼202层\n2. 鞋: 特步2000\n3. 平均心率：149\n4. 整体感觉：累"
        self.assertEqual(parse_messages([msg(climb)]), [])
        congrats = "热烈祝贺获得从化一百男子100K组别第四，太强了！配速心率步频都很稳"
        self.assertEqual(parse_messages([msg(congrats)]), [])

    def test_type_rules(self):
        cases = {"1.1月11日厦马\n配速：544\n心率：167\n鞋：特步": "比赛",
                 "1.1月11日 有氧跑10km\n配速：600\n心率：140\n鞋：特步": "有氧跑",
                 "1.1月11日 恢复跑6km\n配速：700\n心率：130\n鞋：特步": "恢复跑"}
        for text, want in cases.items():
            es = parse_messages([msg(text)])
            self.assertEqual(es[0]["training_type"], want, text)


if __name__ == "__main__":
    unittest.main()
