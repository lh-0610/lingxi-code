"""数按格式写成字（src/number_text.py）。预期都是真 Excel 显示的（2026-12-26 抄的），逐个比在 test_office_real.py。"""
import datetime as dt

import pytest

from src import number_text as T

NOON = dt.datetime(2026, 12, 26, 15, 7, 9)


@pytest.mark.parametrize("fmt, parts", [
    ('0;[Red]-0;"a;b"\\;', ["0", "[Red]-0", '"a;b"\\;']), ("[a;b]0;0", ["[a;b]0", "0"]),
    ("0;[Red;0", ["0", "[Red", "0"]), ('[x]0;[y;"[;";[z;0', ["[x]0", "[y", '"[;"', "[z", "0"])])          # 没有 ] 收尾的 [ 只是一个字，后面的分号照常分段
def test_sections_split_the_way_they_always_did(fmt, parts):
    assert T.sections(fmt) == parts


def test_a_bracket_that_never_closes_is_plain_text():
    assert T._tokens('[Red]0"[" [x') == [("tag", "Red"), ("code", "0"), ("text", "["), ("text", " "), ("text", "["), ("text", "x")]
    assert T._tokens("[$¥-804]0[[") == [("text", "¥"), ("tag", "$-804"), ("code", "0"), ("text", "["), ("text", "[")]


@pytest.mark.parametrize("value, fmt, text", [
    (1234.5, "General", "1234.5"), (0.1 + 0.2, "General", "0.3"), (1 / 3, "General", "0.333333333"), (1e-7, "General", "0.0000001"), (5.0, "General", "5"),
    (2.675, "0.00", "2.68"), (1.005, "0.00", "1.01"), (99.995, "0.00", "100.00"), (-0.004, "0.00", "0.00"), (-1234.5, "#,##0.00", "-1,234.50"), (1234567.891, "#,##0", "1,234,568"),
    (100000, "#,##0", "100,000"), (12, "#,##0", "12"), (0.125, "0.0%", "12.5%"), (1234.5, "¥#,##0.00", "¥1,234.50"), (-1234.5, '"¥"#,##0.00;[Red]\\-"¥"#,##0.00', "-¥1,234.50"),
    (12.5, "[$¥-804]#,##0.00", "¥12.50"), (12, "000000", "000012"), (1234567.891, '#,##0.0,,"M"', "1.2M"), (1234, "0,", "1"), (0.5, "#.##", ".5"), (0.5, "0.0#", "0.5"), (12, "#.##", "12."),
    (0, "0;-0;零", "零"), (-3, "0;-0;零", "-3"), (12345, '[>=10000]0.0,"千";0', "12.3千"), (12, '[>=10000]0.0,"千";0', "12"), (12345678, "000-0000", "1234-5678"), (20300405, "0000-00-00", "2030-04-05"),
    (1234.5, "0.00E+00", "1.23E+03"), (1234567.891, "##0.0E+0", "1.2E+6"), (0.005, "0.00E+00", "5.00E-03"), (3, "+0;-0;0", "+3"), (3, "共 0 件", "共 3 件"), (12, "@", "12"),
    (1234, "[DBNum2][$-804]General", "壹仟贰佰叁拾肆"), (-1234.5, "[DBNum2][$-804]General", "-壹仟贰佰叁拾肆.伍"), (True, "0", "TRUE"), (None, "0", "")])
def test_numbers(value, fmt, text):
    assert T.show(value, fmt).strip() == text


@pytest.mark.parametrize("fmt, text", [
    ("yyyy-mm-dd", "2026-12-26"), ("yyyy/m/d", "2026/12/26"), ('yyyy"年"m"月"d"日"', "2026年12月26日"), ("m/d/yy", "12/26/26"), ("d-mmm-yy", "26-Dec-26"), ("mmmm d, yyyy", "December 26, 2026"),
    ("yyyy-mm-dd hh:mm", "2026-12-26 15:07"), ("h:mm AM/PM", "3:07 PM"), ("mm:ss", "07:09"), ("m/d h:mm", "12/26 15:07"), ("[$-804]aaaa", "星期六"), ("aaa", "六"), ("dddd", "Saturday"), ("上午/下午h时mm分", "下午3时07分"),
    ("[DBNum1][$-804]yyyy年m月d日", "二〇二六年十二月二十六日"), ("General", "2026-12-26"), ("0.00", "2026-12-26")])
def test_dates(fmt, text):
    assert T.show(NOON, fmt) == text


def test_times():
    assert T.show(dt.time(9, 5), "h:mm") == "9:05" and T.show(dt.timedelta(hours=30, minutes=5), "[h]:mm") == "30:05" and T.show(dt.date(2026, 1, 5), "m月d日") == "1月5日"


def test_words():
    assert T.show("张三", "0.00") == "张三" and T.show("张三", '"客户："@') == "客户：张三" and T.show("x", '0;0;0;"["@"]"') == "[x]"


@pytest.mark.parametrize("value, text", [
    (1234.5, "壹仟贰佰叁拾肆元伍角整"), (0, "零元整"), (0.05, "伍分"), (0.5, "伍角整"), (1200.05, "壹仟贰佰元零伍分"), (1409.5, "壹仟肆佰零玖元伍角整"), (6007.14, "陆仟零柒元壹角肆分"), (100000, "壹拾万元整"),
    (10010.1, "壹万零壹拾元壹角整"), (100000001, "壹亿零壹元整"), (2.3e12, "贰万叁仟亿元整"), (1.999, "贰元整"), (-5, "负伍元整"), (1.005, "壹元零壹分"), (16409.02, "壹万陆仟肆佰零玖元零贰分"), (30000000, "叁仟万元整")])
def test_amounts_in_capitals(value, text):
    """例子有几个是《支付结算办法》里的。"""
    assert T.amount(value) == text


@pytest.mark.parametrize("fmt, text", [
    ("mm-dd-yy", "2026/1/5"), ("m/d/yy h:mm", "2026/1/5 15:04"), ("[$-F800]dddd\\,\\ mmmm\\ dd\\,\\ yyyy", "2026年1月5日"), ("[$-F400]h:mm:ss\\ AM/PM", "15:04:05"),
    ("m/d/yyyy", "1/5/2026"), ("d-mmm-yy", "5-Jan-26")])
def test_dates_that_follow_the_system(fmt, text):
    """直接敲一个日期，存的就是第一种。显示成什么是 2026-12-26 问这台机器上的真 Excel 抄的。以前合同里填出来是「01-05-26」。"""
    assert T.show(dt.datetime(2026, 1, 5, 15, 4, 5), fmt) == text
