"""Checks of the parts of the servers: what BMCs and sensors say about them, their logs, and what D-aquila makes of it.

The answers have the form that the makers describe and that people have shown, cut to what counts. All names and numbers in them are made up.
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, disks, parts  # noqa: E402
from tests.test_disks import DAY, DELL_EXPAND, DOT, FIRST_LEVEL, HOUR, NOW, PASSWORD, UTC, Bmc, Looking, at  # noqa: E402


FINE = {"State": "Enabled", "Health": "OK"}
WARNS, FAILS, GONE = {"State": "Enabled", "Health": "Warning"}, {"State": "Enabled", "Health": "Critical"}, {"State": "Absent"}


def a_server(vendor, places, ways=(), expand=None):
    """A BMC from its pages. A list of them stands for a collection with these members."""
    there = {"/redfish/v1": {
        "RedfishVersion": "1.11.0", "Vendor": vendor, "Systems": at("/redfish/v1/Systems"), "Chassis": at("/redfish/v1/Chassis"), "Managers": at("/redfish/v1/Managers"), "UpdateService": at("/redfish/v1/UpdateService"),
        "Links": {"Sessions": at("/redfish/v1/SessionService/Sessions")}, **({"ProtocolFeaturesSupported": {"ExpandQuery": expand}} if expand else {}),
    }}
    for place, answer in places.items():
        if isinstance(answer, list):
            members = [{"@odata.id": f"{place}/{one.get('Id', number)}", **one} for number, one in enumerate(answer)]
            there[place] = {"Members": [at(one["@odata.id"]) for one in members], "Members@odata.count": len(members)}
            there.update({one["@odata.id"]: one for one in members})
        else:
            there[place] = {"@odata.id": place, **answer} if isinstance(answer, dict) else answer
    return Bmc(there, ways)


def is_now(seconds, zone=timezone.utc):
    return datetime.fromtimestamp(NOW + seconds, zone).isoformat(timespec="seconds")


HOME, BOX, IDRAC = "/redfish/v1/Systems/System.Embedded.1", "/redfish/v1/Chassis/System.Embedded.1", "/redfish/v1/Managers/iDRAC.Embedded.1"


def dell_log(number, code, text, severity="OK", ago=HOUR, category="System Health"):
    return {"@odata.id": f"{IDRAC}/LogServices/Lclog/Entries/{number}", "Id": str(number), "Created": is_now(-ago, timezone(timedelta(hours=-6))), "Message": text, "MessageId": f"IDRAC.2.8.{code}", "Severity": severity, "Oem": {"Dell": {"Category": category}}}


def idrac9(**changes):
    fan = lambda name, reading, status=FINE: {"FanName": f"System Board {name}", "Name": f"System Board {name}", "Reading": reading, "ReadingUnits": "RPM", "LowerThresholdNonCritical": 840, "LowerThresholdCritical": 600, "Status": status}
    supply = lambda number, volts, status, watts: {"Name": f"PS{number} Status", "MemberId": f"PSU.Slot.{number}", "Model": "PWR SPLY,1400W", "SerialNumber": f"CNDUMMY{number}", "PowerCapacityWatts": 1400, "LineInputVoltage": volts, "PowerInputWatts": watts, "LastPowerOutputWatts": watts, "Status": status}
    places = {
        "/redfish/v1/Systems": {"Members": [at(HOME)]},
        HOME: {
            "Manufacturer": "Dell Inc.", "Model": "PowerEdge R750", "SKU": "ABC1234", "SerialNumber": "CNIVC0000000A1", "HostName": "node01", "BiosVersion": "1.12.1", "PowerState": "On", "LastResetTime": is_now(-10 * DAY, timezone(timedelta(hours=-6))),
            "Status": {"State": "Enabled", "Health": "OK", "HealthRollup": "Critical"}, "Processors": at(f"{HOME}/Processors"), "Memory": at(f"{HOME}/Memory"), "Storage": at(f"{HOME}/Storage"),
            "PCIeDevices": [at(f"{BOX}/PCIeDevices/59-0"), at(f"{BOX}/PCIeDevices/0-31")], "Links": {"Chassis": [at(BOX)], "ManagedBy": [at(IDRAC)]},
            "Oem": {"Dell": {"DellSystem": {"SystemGeneration": "15G Monolithic", "BatteryRollupStatus": "OK", "IntrusionRollupStatus": "OK", "StorageRollupStatus": "OK"}}},
        },
        BOX: {"Thermal": at(f"{BOX}/Thermal"), "Power": at(f"{BOX}/Power"), "NetworkAdapters": at(f"{BOX}/NetworkAdapters"), "PhysicalSecurity": {"IntrusionSensor": "Normal"}},
        f"{BOX}/Thermal": {
            "Fans": [fan("Fan1A", 6000), fan("Fan3A", 0, FAILS)], "Redundancy": [{"Name": "System Board Fan Redundancy", "Mode": "N+m", "Status": WARNS}],
            "Temperatures": [
                {"Name": "CPU1 Temp", "ReadingCelsius": 61, "UpperThresholdNonCritical": 90, "UpperThresholdCritical": 95, "PhysicalContext": "CPU", "Status": FINE},
                {"Name": "System Board Inlet Temp", "ReadingCelsius": 23, "UpperThresholdNonCritical": 38, "UpperThresholdCritical": 42, "PhysicalContext": "SystemBoard", "Status": FINE},
                {"Name": "CPU2 Temp", "ReadingCelsius": None, "Status": GONE},
            ],
        },
        f"{BOX}/Power": {
            "PowerControl": [{"PowerConsumedWatts": 412, "PowerCapacityWatts": 2800}], "PowerSupplies": [supply(1, 230, FINE, 412), supply(2, 0, FAILS, 0)], "Redundancy": [{"Name": "System Board PS Redundancy", "Mode": "Sharing", "Status": FAILS}],
            "Voltages": [{"Name": "CPU1 VCORE PG", "ReadingVolts": 1, "Status": FINE}],
        },
        f"{HOME}/Processors": [
            {"Id": "CPU.Socket.1", "Socket": "CPU.Socket.1", "ProcessorType": "CPU", "Model": "Intel(R) Xeon(R) Gold 6338", "Manufacturer": "Intel", "TotalCores": 32, "TotalThreads": 64, "Status": FINE},
            {"Id": "Video.Slot.7-1", "Name": "GPU in slot 7", "ProcessorType": "GPU", "Model": "NVIDIA A30", "SerialNumber": "GPUDUMMY1", "Status": FINE},
        ],
        f"{HOME}/Memory": [
            {"Id": "DIMM.Socket.A1", "Name": "DIMM A1", "DeviceLocator": "A1", "CapacityMiB": 32768, "OperatingSpeedMhz": 3200, "MemoryDeviceType": "DDR4", "Manufacturer": "Hynix Semiconductor", "PartNumber": "HMA84GR7DJR4N", "SerialNumber": "MEMDUMMY1", "Status": FINE},
            {"Id": "DIMM.Socket.A2", "Name": "DIMM A2", "DeviceLocator": "A2", "CapacityMiB": 32768, "SerialNumber": "MEMDUMMY2", "Metrics": at(f"{HOME}/Memory/A2Metrics"), "Status": WARNS},
        ],
        f"{HOME}/Memory/A2Metrics": {"LifeTime": {"CorrectableECCErrorCount": 5120, "UncorrectableECCErrorCount": 0}},
        f"{HOME}/Storage": [{
            "Id": "RAID.Integrated.1-1", "Name": "PERC H755 Front", "Status": {"State": "Enabled", "Health": "OK", "HealthRollup": "Critical"}, "StorageControllers": [{"Model": "PERC H755 Front", "FirmwareVersion": "52.16.1", "Status": FINE}],
            "Oem": {"Dell": {"DellControllerBattery": {"Name": "Battery on Integrated RAID Controller 1", "PrimaryStatus": "OK", "RAIDState": "Ready"}}},
        }],
        f"{BOX}/PCIeDevices/59-0": {"Id": "59-0", "Name": "GPU in slot 7", "Model": "NVIDIA A30", "SerialNumber": "GPUDUMMY1", "Status": FINE},
        f"{BOX}/PCIeDevices/0-31": {"Id": "0-31", "Name": "C620 Series Chipset LPC Controller", "Status": FINE},
        f"{BOX}/NetworkAdapters": [{"Id": "NIC.Integrated.1", "Model": "Broadcom Adv. Dual 25Gb Ethernet", "Manufacturer": "Broadcom", "SerialNumber": "NICDUMMY1", "NetworkPorts": at(f"{BOX}/NetworkAdapters/NIC.Integrated.1/NetworkPorts"), "Status": FINE}],
        f"{BOX}/NetworkAdapters/NIC.Integrated.1/NetworkPorts": [
            {"Id": "NIC.Integrated.1-1", "LinkStatus": "Up", "CurrentLinkSpeedMbps": 25000, "AssociatedNetworkAddresses": ["02:00:00:00:00:01"], "Status": FINE},
            {"Id": "NIC.Integrated.1-2", "LinkStatus": "Down", "CurrentLinkSpeedMbps": 0, "Status": WARNS},
        ],
        "/redfish/v1/UpdateService": {"FirmwareInventory": at("/redfish/v1/UpdateService/FirmwareInventory")},
        "/redfish/v1/UpdateService/FirmwareInventory": [
            {"Id": "Installed-159-1.12.1", "Name": "BIOS", "Version": "1.12.1"}, {"Id": "Previous-159-1.10.2", "Name": "BIOS", "Version": "1.10.2"}, {"Id": "Installed-25227-6.10.80.00", "Name": "Integrated Dell Remote Access Controller", "Version": "6.10.80.00"},
        ],
        IDRAC: {"Model": "15G Monolithic", "FirmwareVersion": "6.10.80.00", "DateTime": is_now(0), "LogServices": at(f"{IDRAC}/LogServices")},
        f"{IDRAC}/LogServices": [{"Id": name, "Entries": at(f"{IDRAC}/LogServices/{name}/Entries")} for name in ("Sel", "Lclog", "FaultList")],
        f"{IDRAC}/LogServices/Sel/Entries": {"Members": [
            {"@odata.id": f"{IDRAC}/LogServices/Sel/Entries/2", "Id": "2", "Created": is_now(-HOUR, timezone(timedelta(hours=-6))), "Message": "Fan 3A RPM is less than the lower critical threshold.", "MessageId": "FAN0001", "SensorType": "Fan", "Severity": "Critical"},
            {"@odata.id": f"{IDRAC}/LogServices/Sel/Entries/1", "Id": "1", "Created": is_now(-90 * DAY), "Message": "Log cleared.", "MessageId": "SEL9900", "SensorType": None, "Severity": "OK"},
        ]},
        f"{IDRAC}/LogServices/Lclog/Entries": {"Members": [
            dell_log(904, "FAN0001", "Fan 3A RPM is less than the lower critical threshold.", "Critical"), dell_log(903, "USR0030", "Successfully logged in using monitor, from 192.0.2.9 and REDFISH.", category="Audit"),
            dell_log(902, "PSU0003", "The power input for power supply 2 is lost.", "Critical", 2 * HOUR), dell_log(901, "MEM0701", "Correctable memory error rate exceeded for DIMM_A2.", "Warning", 3 * HOUR),
        ]},
    }
    places.update(changes)
    return a_server("Dell", places, (FIRST_LEVEL,), DELL_EXPAND)


def idrac10():
    """The older pages for heat and power are gone. Everything is in subsystems and sensors."""
    sensor = lambda key, name, kind, reading, unit, **limits: {"Id": key, "Name": name, "ReadingType": kind, "Reading": reading, "ReadingUnits": unit, "Status": FINE, "Thresholds": {level: {"Reading": value} for level, value in limits.items()}}
    supply = f"{BOX}/PowerSubsystem/PowerSupplies"
    return a_server("Dell", {
        "/redfish/v1/Systems": {"Members": [at(HOME)]},
        HOME: {"Manufacturer": "Dell Inc.", "Model": "PowerEdge R770", "SKU": "ABC1235", "BiosVersion": "1.2.6", "PowerState": "On", "Status": {**FINE, "HealthRollup": "Warning"}, "Links": {"Chassis": [at(BOX)], "ManagedBy": [at(IDRAC)]}},
        BOX: {name: at(f"{BOX}/{name}") for name in ("ThermalSubsystem", "PowerSubsystem", "Sensors", "EnvironmentMetrics")},
        f"{BOX}/ThermalSubsystem": {"Fans": at(f"{BOX}/ThermalSubsystem/Fans"), "FanRedundancy": [{"RedundancyType": "NPlusM", "Status": FINE}]},
        f"{BOX}/ThermalSubsystem/Fans": [{"Id": "Fan.Embedded.1A", "Name": "Fan 1A", "SpeedPercent": {"Reading": 31, "SpeedRPM": 7200}, "Status": FINE}],
        f"{BOX}/Sensors": [
            sensor("SystemBoardInletTemp", "System Board Inlet Temp", "Temperature", 24, "Cel", UpperCaution=38, UpperCritical=42), sensor("CPU1Temp", "CPU1 Temp", "Temperature", 97, "Cel", UpperCaution=92, UpperCritical=96) | {"Status": {"State": "Enabled"}},
            sensor("PS1Voltage1", "PS1 Voltage 1", "Voltage", 230, "V"), sensor("Fan1A", "System Board Fan1A", "Rotational", 7200, "RPM"),
        ],
        f"{BOX}/PowerSubsystem": {"PowerSupplies": at(supply), "PowerSupplyRedundancy": [{"Status": FINE}]},
        supply: [{"Id": "PSU.Slot.1", "Name": "PS1 Status", "PowerCapacityWatts": 1500, "Model": "PWR SPLY,1500W", "Metrics": at(f"{supply}/PSU.Slot.1/Metrics"), "LineInputStatus": "Normal", "Status": FINE}],
        f"{supply}/PSU.Slot.1/Metrics": {"InputPowerWatts": {"Reading": 520}, "OutputPowerWatts": {"Reading": 498}, "InputVoltage": {"Reading": 229}},
        f"{BOX}/EnvironmentMetrics": {"PowerWatts": {"Reading": 531}},
        IDRAC: {"Model": "17G Monolithic", "FirmwareVersion": "1.20.50.50"},
    }, (FIRST_LEVEL,), DELL_EXPAND)


ONE, HPE_BOX, ILO = "/redfish/v1/Systems/1", "/redfish/v1/Chassis/1", "/redfish/v1/Managers/1"
IML = f"{ONE}/LogServices/IML/Entries"


def hpe_log(number, text, kind, severity="Critical", ago=HOUR, **more):
    return {"Id": str(number), "Created": is_now(-ago).replace("+00:00", "Z"), "Message": text, "Severity": "Warning" if severity in {"Caution", "Repaired"} else severity, "Oem": {"Hpe": {"ClassDescription": kind, "Severity": severity, **more}}}


def ilo5(entries=None):
    supply = lambda number, state, said, watts: {"MemberId": str(number - 1), "Name": "HpeServerPowerSupply", "Model": "865414-B21", "SerialNumber": f"PSDUMMY{number}", "PowerCapacityWatts": 800, "LastPowerOutputWatts": watts, "LineInputVoltage": 229 if watts else 0, "Status": state, "Oem": {"Hpe": {"BayNumber": number, "PowerSupplyStatus": {"State": said}}}}
    return a_server("HPE", {
        "/redfish/v1/Systems": {"Members": [at(f"{ONE}/")]},
        ONE: {
            "Manufacturer": "HPE", "Model": "ProLiant DL380 Gen10", "SKU": "868703-B21", "SerialNumber": "CZDUMMY001", "BiosVersion": "U30 v2.80 (09/14/2023)", "PowerState": "On", "Status": {**FINE, "HealthRollup": "Warning"}, "Memory": at(f"{ONE}/Memory/"), "LogServices": at(f"{ONE}/LogServices/"),
            "Links": {"Chassis": [at(f"{HPE_BOX}/")], "ManagedBy": [at(f"{ILO}/")]}, "Oem": {"Hpe": {"AggregateHealthStatus": {"AggregateServerHealth": "Warning", "Storage": {"Status": {"Health": "OK"}}}}},
        },
        HPE_BOX: {"Thermal": at(f"{HPE_BOX}/Thermal/"), "Power": at(f"{HPE_BOX}/Power/"), "Oem": {"Hpe": {"SmartStorageBattery": [{"Index": 1, "Model": "875241-B21", "ProductName": "HPE Smart Storage Battery", "ChargeLevelPercent": 99, "Status": FINE}]}}},
        f"{HPE_BOX}/Thermal": {
            "Fans": [{"Name": "Fan 1", "Reading": 28, "ReadingUnits": "Percent", "Status": FINE}, {"Name": "Fan 2", "Reading": 0, "Status": GONE}],
            "Temperatures": [{"Name": "01-Inlet Ambient", "ReadingCelsius": 21, "UpperThresholdCritical": 42, "UpperThresholdFatal": 47, "PhysicalContext": "Intake", "Status": FINE}, {"Name": "05-P2 DIMM 1-6", "ReadingCelsius": 0, "Status": GONE}],
        },
        f"{HPE_BOX}/Power": {"PowerControl": [{"PowerConsumedWatts": 233}], "PowerSupplies": [supply(1, FINE, "Ok", 233), supply(2, WARNS, "ACPowerLost", 0)]},
        f"{ONE}/Memory": [
            {"Id": "proc1dimm1", "DeviceLocator": "PROC 1 DIMM 1", "CapacityMiB": 32768, "OperatingSpeedMhz": 2933, "MemoryDeviceType": "DDR4", "Manufacturer": "HPE", "PartNumber": "P00924-B21", "Oem": {"Hpe": {"DIMMStatus": "GoodInUse"}}, "Status": FINE},
            {"Id": "proc1dimm2", "DeviceLocator": "PROC 1 DIMM 2", "CapacityMiB": 0, "Oem": {"Hpe": {"DIMMStatus": "NotPresent"}}, "Status": GONE},
            {"Id": "proc1dimm3", "DeviceLocator": "PROC 1 DIMM 3", "CapacityMiB": 32768, "Oem": {"Hpe": {"DIMMStatus": "Degraded"}}, "Status": FINE},
        ],
        ILO: {"Model": "iLO 5", "FirmwareVersion": "iLO 5 v2.72", "DateTime": is_now(0).replace("+00:00", "Z")},
        f"{ONE}/LogServices": [{"Id": "IML", "Name": "Integrated Management Log", "Entries": at(f"{IML}/")}, {"Id": "SL", "Name": "Security Log", "Entries": at(f"{ONE}/LogServices/SL/Entries/")}],
        IML: entries or [
            hpe_log(1, "System Power Supply: General Failure (Power Supply 1)", "Power", "Repaired", 40 * DAY, Repaired=True), hpe_log(2, "System Power Supply: Input Power Loss (Power Supply 2)", "Power", "Caution", RecommendedAction="Check the power cord."),
        ],
    })


def ilo6():
    place = ilo5()
    pages = place.places
    pages[ONE].update(Model="ProLiant DL380 Gen11")
    pages[ILO].update(Model="iLO 6", FirmwareVersion="iLO 6 v1.55")
    pages[HPE_BOX].update(NetworkAdapters=at(f"{HPE_BOX}/NetworkAdapters/"))
    pages[f"{HPE_BOX}/NetworkAdapters"] = {"Members": [at(f"{HPE_BOX}/NetworkAdapters/DE07A000/")]}
    pages[f"{HPE_BOX}/NetworkAdapters/DE07A000"] = {"Id": "DE07A000", "Name": "Mellanox MCX623106", "Ports": at(f"{HPE_BOX}/NetworkAdapters/DE07A000/Ports/"), "Controllers": [{"FirmwarePackageVersion": "22.36.1010"}], "Status": FINE}
    pages[f"{HPE_BOX}/NetworkAdapters/DE07A000/Ports"] = {"Members": [at(f"{HPE_BOX}/NetworkAdapters/DE07A000/Ports/1/")]}
    pages[f"{HPE_BOX}/NetworkAdapters/DE07A000/Ports/1"] = {"Id": "1", "LinkStatus": "LinkUp", "CurrentSpeedGbps": 100, "Ethernet": {"AssociatedMACAddresses": ["02:00:00:00:00:07"]}, "Status": FINE}
    return place


SMC_LOG = f"{ONE}/LogServices/Log1/Entries"


def supermicro():
    """With a voltage among the temperatures, millivolts, empty places for fans, and three copies of the firmware."""
    return a_server("Supermicro", {
        "/redfish/v1/Systems": {"Members": [at(ONE)]},
        ONE: {"Manufacturer": "Supermicro", "Model": "SYS-420GP-TNR", "SerialNumber": "SDUMMY0001", "BiosVersion": "1.9a", "PowerState": "On", "Status": {**FINE, "HealthRollup": "OK"}, "LogServices": at(f"{ONE}/LogServices"), "Links": {"Chassis": [at(HPE_BOX)], "ManagedBy": [at(ILO)]}},
        HPE_BOX: {"Thermal": at(f"{HPE_BOX}/Thermal"), "Power": at(f"{HPE_BOX}/Power"), "PhysicalSecurity": {"IntrusionSensor": "HardwareIntrusion"}, "PCIeDevices": at(f"{HPE_BOX}/PCIeDevices")},
        f"{HPE_BOX}/Thermal": {
            "Fans": [{"Name": "FAN1", "Reading": 9800, "ReadingUnits": "RPM", "LowerThresholdCritical": 420, "Status": FINE}, {"Name": "FAN2", "Reading": None, "ReadingUnits": "RPM", "Status": GONE}],
            "Temperatures": [{"Name": "CPU1 Temp", "ReadingCelsius": 55, "UpperThresholdCritical": 100, "Status": FINE}, {"Name": "GPU3 Temp", "ReadingCelsius": 88, "UpperThresholdNonCritical": 85, "UpperThresholdCritical": 95, "Status": WARNS}],
        },
        f"{HPE_BOX}/Power": {
            "PowerControl": {"PowerConsumedWatts": 1830, "Oem": {"Supermicro": {"Battery": {"Name": "Battery", "Status": FINE}}}},
            "PowerSupplies": [{"MemberId": "0", "Name": "Power Supply Bay 1", "PowerCapacityWatts": 2000, "PowerInputWatts": 930, "LineInputVoltage": 230, "Status": FINE}, {"MemberId": "1", "Name": "Power Supply Bay 2", "Status": GONE}],
            "Voltages": [{"Name": "12V", "ReadingVolts": 12160, "Status": FINE}, {"Name": "VBAT", "ReadingVolts": 2.4, "LowerThresholdCritical": 2.5, "Status": FAILS}],
        },
        f"{HPE_BOX}/PCIeDevices": [{"Id": "GPU1", "Name": "GPU1", "Model": "NVIDIA A100", "Manufacturer": "NVIDIA", "SerialNumber": "GPUDUMMY2", "Status": FINE}, {"Id": "NIC1", "Name": "Ethernet Controller", "Status": FINE}],
        "/redfish/v1/UpdateService": {"FirmwareInventory": at("/redfish/v1/UpdateService/FirmwareInventory")},
        "/redfish/v1/UpdateService/FirmwareInventory": [{"Id": key, "Name": key, "Version": version} for key, version in (("BMC", "01.03.06"), ("BIOS", "1.9a"), ("Backup_BMC", "01.02.01"), ("Golden_BIOS", "1.0"), ("Staging_BMC", "01.03.06"))],
        ILO: {"Model": "ASPEED", "FirmwareVersion": "01.03.06"},
        f"{ONE}/LogServices": [{"Id": "Log1", "Name": "System Event Log Service", "Entries": at(SMC_LOG)}],
        SMC_LOG: [
            {"Id": "1", "Created": "2025-13-45 what", "Message": "[SEC-0000] General chassis intrusion", "SensorType": "Physical Chassis Security", "Severity": "Critical"},
            {"Id": "2", "Created": "2026-12-20T09:15:00", "Message": "[TMP-0001] GPU3 Temp upper non-critical", "SensorType": "Temperature", "Severity": "Warning"},
        ],
    })


def openbmc():
    """An NVIDIA board: the graphics cards have a system of their own, and a crossed limit is written down as "OK"."""
    host, board, tray, bmc = "/redfish/v1/Systems/system", "/redfish/v1/Systems/HGX_Baseboard_0", "/redfish/v1/Chassis/Tray", "/redfish/v1/Managers/bmc"
    entry = lambda key, kind, name: {"Id": key, "Created": is_now(-HOUR), "Severity": "OK", "Resolved": False, "MessageId": f"OpenBMC.0.4.SensorThreshold{kind}", "Message": f"{name} sensor crossed a limit. Reading=93."}
    return a_server("OpenBMC", {
        "/redfish/v1/Systems": {"Members": [at(board), at(host)]},
        host: {"Manufacturer": "Example", "Model": "GX8", "SerialNumber": "GXDUMMY1", "BiosVersion": "0.7", "PowerState": "On", "Status": {**FINE, "HealthRollup": "OK"}, "LogServices": at(f"{host}/LogServices")},
        board: {"Id": "HGX_Baseboard_0", "Processors": at(f"{board}/Processors"), "Status": FINE},
        f"{board}/Processors": [{"Id": f"GPU_SXM_{number}", "ProcessorType": "GPU", "Model": "H200", "Manufacturer": "NVIDIA", "SerialNumber": f"SXMDUMMY{number}", "Status": FINE} for number in (1, 2)],
        "/redfish/v1/Chassis": {"Members": [at("/redfish/v1/Chassis/Empty"), at(tray)]},
        "/redfish/v1/Chassis/Empty": {"Id": "Empty"},
        tray: {"Sensors": at(f"{tray}/Sensors")},
        f"{tray}/Sensors": [
            {"Id": "temperature_inlet", "Name": "Inlet Temp", "ReadingType": "Temperature", "Reading": 25.4, "ReadingUnits": "Cel", "Status": FINE}, {"Id": "GPU_1_DTS", "Name": "GPU 1 Tlimit Margin", "ReadingType": "Temperature", "Reading": 44, "Status": FINE},
        ],
        "/redfish/v1/Managers": {"Members": [at(bmc)]},
        bmc: {"Model": "OpenBmc", "FirmwareVersion": "25.04-1"},
        f"{host}/LogServices": [{"Id": "Dump", "Entries": at(f"{host}/LogServices/Dump/Entries")}, {"Id": "EventLog", "Name": "Event Log Service", "Entries": at(f"{host}/LogServices/EventLog/Entries")}],
        f"{host}/LogServices/EventLog/Entries": [entry("1798060000", "WarningHighGoingHigh", "GPU 1 Temp"), entry("1798060000_1", "CriticalHighGoingHigh", "GPU 2 Temp")],
    })


class Asking(Looking):
    KIND = parts.Servers

    def server(self, bmc, name="node01", address="10.0.0.11"):
        self.network.there[address], self.boards[name] = bmc, address
        return bmc

    def report(self, bmc=None, later=0):
        if bmc:
            self.server(bmc)
        self.look(later)
        self.assertEqual(self.trouble(), {})
        return self.sources.reports()[0]

    @staticmethod
    def said(report, kind):
        return [(one["name"], one["level"], one["why"]) for one in report["parts"].get(kind, [])]

    @staticmethod
    def values(report, kind, name, *keys):
        found = next(one for one in report["parts"][kind] if one["name"] == name)
        return [found.get(key) for key in keys]

    def log(self, **where):
        return [(entry["level"], entry["part"], entry["text"]) for entry in self.sources.book.entries(**where)]


class Makers(Asking):
    def test_idrac_9(self):
        report = self.report(idrac9())
        self.assertEqual([report[key] for key in ("vendor", "model", "tag", "serial", "bios", "bmc", "board", "power", "started", "watts", "clock")], ["Dell", "PowerEdge R750", "ABC1234", "CNIVC0000000A1", "1.12.1", "6.10.80.00", "iDRAC 9", "on", NOW - 10 * DAY, 412.0, None])
        self.assertEqual(self.said(report, "fan"), [("Fan 1A", "ok", ""), ("Fan 3A", "bad", parts.STOPPED), ("팬 예비", "note", parts.NOT_SPARE)])
        self.assertEqual(self.said(report, "power"), [("PSU 1", "ok", ""), ("PSU 2", "note", parts.NO_CURRENT), ("전원 예비", "note", parts.NOT_SPARE)])
        self.assertEqual(self.values(report, "power", "PSU 1", "watts", "watts_in", "most", "volts", "serial"), [412.0, 412.0, 1400.0, 230.0, "CNDUMMY1"])
        self.assertEqual(self.said(report, "temperature"), [("CPU1 Temp", "ok", ""), ("Inlet Temp", "ok", "")])
        self.assertEqual(self.values(report, "temperature", "Inlet Temp", "celsius", "high", "high_bad", "inlet"), [23.0, 38.0, 42.0, True])
        self.assertEqual(self.said(report, "memory"), [("DIMM A1", "ok", ""), ("DIMM A2", "warn", parts.ODD)])
        self.assertEqual(self.values(report, "memory", "DIMM A1", "size", "mhz", "type"), [32 << 30, 3200, "DDR4"])
        self.assertEqual(self.values(report, "memory", "DIMM A2", "corrected", "uncorrected"), [5120, 0])
        self.assertEqual(self.said(report, "processor"), [("CPU 1", "ok", "")])
        self.assertEqual(self.said(report, "card"), [("GPU in slot 7", "ok", ""), ("PERC H755 Front", "ok", "")])  # The graphics card is told twice, and the chipset is no card.
        self.assertEqual(self.said(report, "network"), [("NIC.Integrated.1-1", "ok", ""), ("NIC.Integrated.1-2", "note", parts.ODD)])
        self.assertEqual(self.values(report, "network", "NIC.Integrated.1-1", "link", "mbps", "mac"), [True, 25000, "02:00:00:00:00:01"])
        self.assertEqual(self.said(report, "battery"), [("RAID battery RAID.Integrated.1-1", "ok", "")])
        self.assertEqual(self.said(report, "intrusion"), [(parts.COVER, "ok", "")])
        self.assertEqual(report["firmware"], [{"name": "BIOS", "version": "1.12.1"}, {"name": "Integrated Dell Remote Access Controller", "version": "6.10.80.00"}])
        self.assertNotIn("other", report["parts"])

    def test_the_two_logs_of_an_idrac_are_one(self):
        self.report(idrac9())
        self.assertEqual(self.log(), [
            ("bad", "fan", "Fan 3A RPM is less than the lower critical threshold."), ("bad", "power", "The power input for power supply 2 is lost."), ("warn", "memory", "Correctable memory error rate exceeded for DIMM_A2."), ("info", "other", "Log cleared."),
        ])

    def test_idrac_10(self):
        report = self.report(idrac10())
        self.assertEqual([report[key] for key in ("tag", "bmc", "board", "watts")], ["ABC1235", "1.20.50.50", "iDRAC 10", 531.0])
        self.assertEqual(self.said(report, "fan"), [("Fan 1A", "ok", ""), ("팬 예비", "ok", "")])
        self.assertEqual(self.values(report, "fan", "Fan 1A", "rpm", "percent"), [7200.0, 31.0])
        self.assertEqual(self.said(report, "temperature"), [("Inlet Temp", "ok", ""), ("CPU1 Temp", "bad", "기준 96°C 이상")])
        self.assertEqual(self.values(report, "power", "PSU 1", "watts", "watts_in", "volts", "most"), [498.0, 520.0, 229.0, 1500.0])

    def test_ilo_5(self):
        report = self.report(ilo5())
        self.assertEqual([report[key] for key in ("vendor", "tag", "bmc", "board", "watts")], ["HPE", "CZDUMMY001", "2.72", "iLO 5", 233.0])
        self.assertEqual(self.said(report, "fan"), [("Fan 1", "ok", ""), ("Fan 2", "empty", "")])
        self.assertEqual(self.values(report, "fan", "Fan 1", "rpm", "percent"), [None, 28.0])
        self.assertEqual(self.said(report, "temperature"), [("Inlet Ambient", "ok", "")])
        self.assertEqual(self.said(report, "power"), [("PSU 1", "ok", ""), ("PSU 2", "note", parts.NO_CURRENT)])
        self.assertEqual(self.said(report, "memory"), [("PROC 1 DIMM 1", "ok", ""), ("PROC 1 DIMM 2", "empty", ""), ("PROC 1 DIMM 3", "warn", parts.HPE_MEMORY["degraded"])])
        self.assertEqual(self.values(report, "battery", "HPE Smart Storage Battery", "percent"), [99.0])
        entries = self.sources.book.entries()
        self.assertEqual([(entry["level"], entry["part"], entry.get("fixed", False), entry.get("todo", "")) for entry in entries], [("warn", "power", False, "Check the power cord."), ("info", "power", True, "")])

    def test_ilo_6(self):
        report = self.report(ilo6())
        self.assertEqual([report["board"], report["bmc"]], ["iLO 6", "1.55"])
        self.assertEqual(self.said(report, "network"), [("DE07A000-1", "ok", "")])
        self.assertEqual(self.values(report, "network", "DE07A000-1", "mbps", "mac", "firmware"), [100000, "02:00:00:00:00:07", "22.36.1010"])

    def test_supermicro(self):
        report = self.report(supermicro())
        self.assertEqual([report[key] for key in ("vendor", "tag", "bmc", "board", "watts")], ["Supermicro", "SDUMMY0001", "01.03.06", "", 1830.0])
        self.assertEqual(self.said(report, "fan"), [("FAN1", "ok", ""), ("FAN2", "empty", "")])
        self.assertEqual(self.said(report, "temperature"), [("CPU1 Temp", "ok", ""), ("GPU3 Temp", "warn", "기준 85°C 이상")])
        self.assertEqual(self.said(report, "power"), [("PSU 1", "ok", ""), ("PSU 2", "empty", "")])
        self.assertEqual(self.values(report, "voltage", "12V", "volts"), [12.16])
        self.assertEqual(self.said(report, "battery"), [("Battery", "ok", ""), ("VBAT", "bad", "기준 2.5 V 이하")])
        self.assertEqual(self.said(report, "intrusion"), [(parts.COVER, "note", parts.OPEN)])  # Nobody ever saw it closed.
        self.assertEqual(self.said(report, "card"), [("GPU1", "ok", "")])
        self.assertEqual(report["firmware"], [{"name": "BMC", "version": "01.03.06"}, {"name": "BIOS", "version": "1.9a"}])
        first, second = sorted(self.sources.book.entries(), key=lambda entry: entry["id"])
        self.assertEqual((first["time"], first["doubt"], first["part"]), (None, "none", "other"))
        self.assertEqual((second["time"], second["doubt"], second["part"]), (NOW - 4 * DAY + 9.25 * HOUR, "zone", "temperature"))

    def test_openbmc(self):
        report = self.report(openbmc())
        self.assertEqual([report[key] for key in ("model", "bios", "bmc", "board")], ["GX8", "0.7", "25.04-1", "OpenBMC"])
        self.assertEqual(self.said(report, "card"), [("GPU_SXM_1", "ok", ""), ("GPU_SXM_2", "ok", "")])
        self.assertEqual(self.said(report, "temperature"), [("Inlet Temp", "ok", "")])
        self.assertEqual(sorted(level for level, _, _ in self.log()), ["bad", "warn"])

    def test_a_strange_answer_does_not_break_the_others(self):
        for odd in (None, 7, "x", [], [None, 3, "x"], {"Reading": {}}, True):
            with self.subTest(odd=odd):
                self.setUp()
                bmc = idrac9()
                for place, answer in list(bmc.places.items()):
                    if place.startswith((BOX, f"{HOME}/", IDRAC)) and isinstance(answer, dict):
                        bmc.places[place] = {key: odd if key not in {"@odata.id", "Members", "Id"} else value for key, value in answer.items()}
                self.assertEqual(self.report(bmc)["tag"], "ABC1234")

    def test_every_field_of_every_page_may_be_strange(self):
        def strange(value, odd):
            return {key: value[key] if key in {"@odata.id", "Members", "Id"} else odd for key in value} if isinstance(value, dict) else value

        for make in (idrac10, ilo6, supermicro, openbmc):
            for odd in (None, -1, "NaN", ["x"], {"a": 1}):
                with self.subTest(make=make.__name__, odd=odd), self.assertNoLogs("uvicorn.error"):
                    self.setUp()
                    bmc = make()
                    for place, answer in list(bmc.places.items()):
                        for name, value in answer.items():
                            if isinstance(value, list) and name != "Members":
                                answer[name] = [strange(one, odd) for one in value]
                    self.report(bmc)


class Manners(Asking):
    def test_what_seldom_changes_is_seldom_asked(self):
        self.server(idrac9())
        first, second = self.paths(), self.paths(later=300)
        self.assertLess(len(second), 12)
        self.assertIn(f"{BOX}/Thermal", second)
        self.assertFalse([path for path in second if "/Memory" in path or "Firmware" in path or "PCIe" in path])
        self.assertGreater(len(first), len(second))
        later = self.paths(later=1800)
        self.assertTrue([path for path in later if "/Memory" in path])
        self.assertFalse([path for path in later if "Firmware" in path])

    def test_everything_is_asked_when_the_health_changes(self):
        bmc = self.server(idrac9())
        self.look()
        bmc.places[HOME]["Status"] = {**FINE, "HealthRollup": "Warning"}
        self.assertTrue([path for path in self.paths(later=300) if "/Memory" in path])

    def test_two_sources_try_a_wrong_password_once(self):
        turns, board = disks.Turns(), {"node01": "10.0.0.11"}
        self.network.there["10.0.0.11"], self.boards = idrac9(), board
        others = disks.Boards(self.network, UTC, turns)
        self.sources = parts.Servers(self.network, UTC, turns)
        asked = self.look(password="wrong")
        self.assertEqual(self.trouble(), {"refused": ["node01"]})
        self.network.asked = []
        others.look([known.board for known in self.sources._known.values()])
        self.assertEqual((self.network.asked, others.trouble()["refused"]), ([], ["node01"]))
        self.assertTrue(asked)
        self.assertEqual(self.look(later=600, password="wrong"), [])
        self.assertTrue(self.look(later=400, password="wrong"))

    def test_a_refused_page_costs_only_what_is_on_it(self):
        bmc = idrac9(**{f"{HOME}/Memory": 403, f"{BOX}/Power": 500, f"{IDRAC}/LogServices": 403})
        report = self.report(bmc)
        self.assertNotIn("memory", report["parts"])
        self.assertNotIn("power", report["parts"])
        self.assertEqual(len(report["parts"]["fan"]), 3)

    def test_a_slow_page_leaves_the_last_answer(self):
        bmc = self.server(idrac9())
        self.look()
        answer = bmc.answer

        def slow(path, headers, body):
            if "/Memory" in path:
                raise TimeoutError("timed out")
            return answer(path, headers, body)

        bmc.answer = slow
        self.assertEqual(len(self.report(later=2000)["parts"]["memory"]), 2)
        self.report(later=300)
        self.assertFalse([path for path in self.paths(later=300) if "/Memory" in path])  # Twice was enough.

    def test_one_session_for_all_and_none_stays_behind(self):
        """A BMC has room for a few sessions, and people need them."""
        bmc, turns = self.server(idrac9()), disks.Turns()
        bmc.basic, bmc.offers, closed = False, "", []
        fine = bmc.answer

        def answer(path, headers, body, way=""):
            if way == "DELETE":
                closed.append((path, headers["X-Auth-Token"]))
                return 204, {}, ""
            status, more, text = fine(path, headers, body)
            return status, {**more, "Location": "https://10.0.0.11/redfish/v1/SessionService/Sessions/7"} if "x-auth-token" in more else more, text

        ask = lambda url, headers, body=None, way="": answer(url.removeprefix("https://10.0.0.11"), headers, body, way)
        boards = [disks.power.Board("node01", "10.0.0.11", "monitor", PASSWORD, "")]
        sources = [kind(ask, UTC, turns) for kind in (parts.Servers, disks.Boards)]
        for self.now in (0, 300, 600):
            for one in sources:
                one.look(boards)
        self.assertEqual((bmc.logins, [one.trouble()["refused"] for one in sources]), (1, [[], []]))
        turns.leave(ask, 5, boards)
        self.assertEqual(closed, [])
        turns.leave(ask, 5)
        turns.leave(ask, 5)
        self.assertEqual(closed, [("/redfish/v1/SessionService/Sessions/7", "token1")])

    def test_nothing_secret_is_told(self):
        bmc = self.server(idrac9())
        bmc.answer = mock.Mock(side_effect=KeyError("Tulip,42 x"))
        with self.assertLogs("uvicorn.error") as logs:
            self.look()
        self.assertRegex(logs.output[0], r"node01 says about its parts \(KeyError in line \d+ of disks\.py\)$")
        self.assertNotIn("Tulip", str(logs.output))

    def test_a_server_that_is_off(self):
        bmc = idrac9()
        bmc.places[HOME]["PowerState"] = "Off"
        report = self.report(bmc)
        self.assertEqual({why for kind in ("fan", "temperature", "network") for _, level, why in self.said(report, kind)}, {parts.SERVER_OFF})
        self.assertEqual(self.said(report, "memory")[1][1], "warn")


class Trying(Asking):
    """BMCs in a bad hour."""

    def breaks(self, bmc, *places, answer=(503, {}, "")):
        """From now on these places do not answer as they should."""
        fine = bmc.answer
        bmc.answer = lambda path, headers, body: answer if path.partition("?")[0].rstrip("/") in places else fine(path, headers, body)
        return lambda: setattr(bmc, "answer", fine)

    def test_a_busy_moment_changes_nothing(self):
        for answer in ((503, {}, ""), (500, {}, "{}"), (200, {}, '{"Fans": [{"Name": "Fan1A", "Rea')):
            with self.subTest(answer=answer):
                self.setUp()
                bmc = self.server(idrac9())
                self.look()
                before = self.sources.reports()[0]["parts"]
                mended = self.breaks(bmc, f"{BOX}/Thermal", f"{BOX}/Power", f"{HOME}/Memory/DIMM.Socket.A2", answer=answer)
                for _ in range(2):
                    self.assertEqual(self.report(later=1800 if self.now == 0 else 300)["parts"], before)
                for _ in range(2):
                    self.look(later=300)
                self.assertNotIn("fan", self.sources.reports()[0]["parts"])  # By now that is how it is.
                mended()
                self.look(later=1800)
                self.assertEqual(self.sources.reports()[0]["parts"], before)

    def test_half_a_first_answer_is_asked_again_soon(self):
        bmc = self.server(idrac9())
        mended = self.breaks(bmc, "/redfish/v1", answer=(200, {}, '{"RedfishVersion": "1.1'))
        self.look()
        self.assertEqual(self.trouble(), {"silent": ["node01"]})
        mended()
        self.report(later=120)

    def test_a_repaired_part_stays_repaired(self):
        bmc = self.server(idrac9())
        sick, health = bmc.places[f"{HOME}/Memory/DIMM.Socket.A2"], bmc.places[HOME]["Status"]
        self.assertEqual(self.said(self.report(), "memory")[1][1], "warn")
        sick["Status"], bmc.places[HOME]["Status"] = FINE, {**FINE, "HealthRollup": "OK"}
        self.assertEqual(self.said(self.report(later=300), "memory")[1][1], "ok")
        bmc.places[HOME]["Status"] = health  # Now something else is wrong.
        self.assertEqual(self.said(self.report(later=300), "memory")[1][1], "ok")

    def test_a_list_without_an_end(self):
        bmc = self.server(idrac9())
        fine, entries = bmc.answer, f"{IDRAC}/LogServices/Lclog/Entries"

        def endless(path, headers, body):
            place, _, query = path.partition("?")
            if place not in {f"{HOME}/Memory", "/redfish/v1/Systems", entries}:
                return fine(path, headers, body)
            answer = json.loads(fine(place, headers, body)[2])
            return 200, {}, json.dumps({**answer, "Members@odata.count": 10**9, "Members@odata.nextLink": f"{place}?$skip={int(query.rpartition('=')[2] or 0) + 1}" if place == entries else place})

        bmc.answer = endless
        for _ in range(3):  # A list that is too short counts when the BMC says it twice.
            self.assertLess(len(self.paths(later=300)), 300)
        self.assertEqual((self.trouble(), len(self.sources.reports()[0]["parts"]["memory"]), len(self.log())), ({}, 2, 4))

    def test_a_clock_that_begins_with_1970(self):
        for clock in ("1970-01-01T00:12:00-06:00", "2000-01-01T00:12:00Z"):
            with self.subTest(clock=clock):
                self.setUp()
                bmc = idrac9()
                bmc.places[IDRAC]["DateTime"] = clock
                self.assertLess(self.report(bmc)["clock"], -20 * 365 * DAY)

    def test_what_has_neither_a_number_nor_a_time_is_told_once(self):
        bmc = self.server(supermicro())
        bmc.places[SMC_LOG]["Members"].append(at(f"{SMC_LOG}/last"))
        bmc.places[f"{SMC_LOG}/last"] = {"Id": "last", "Created": "1970-01-01T00:00:12Z", "Message": "[FAN-0002] FAN1 lower critical", "Severity": "Critical"}
        for _ in range(4):
            self.look(later=300)
        self.assertEqual(len(self.log()), 3)
        bmc.places[SMC_LOG]["Members"].append(at(f"{SMC_LOG}/none"))
        bmc.places[f"{SMC_LOG}/none"] = {"Id": "none", "Message": "[FAN-0002] FAN2 lower critical", "Severity": "Critical"}
        for _ in range(4):
            self.look(later=300)
        self.assertEqual(len(self.log()), 4)

    def test_an_empty_answer_does_not_double_the_log(self):
        bmc = self.server(supermicro())
        self.look()
        bmc.places[SMC_LOG]["Members"].append(at(f"{SMC_LOG}/3"))
        bmc.places[f"{SMC_LOG}/3"] = {"Id": "3", "Created": "1970-01-01T00:00:12Z", "Message": "[FAN-0002] FAN1 lower critical", "Severity": "Critical"}
        self.look(later=300)
        members, bmc.places[SMC_LOG]["Members"] = bmc.places[SMC_LOG]["Members"], []
        self.look(later=300)
        bmc.places[SMC_LOG]["Members"] = members
        self.look(later=300)
        self.assertEqual(len(self.log()), 3)

    def test_an_entry_without_a_number(self):
        bmc = self.server(idrac9())
        bmc.places[f"{IDRAC}/LogServices/Sel/Entries"]["Members"] = [{"Message": "Fan 9 failed.", "Severity": "Critical"}]
        for _ in range(3):
            self.look(later=300)
        self.assertEqual((self.trouble(), len([one for one in self.log() if one[2] == "Fan 9 failed."])), ({}, 1))

    def test_a_long_log_of_links_is_read_step_by_step(self):
        bmc = self.server(ilo5([hpe_log(number, f"Fan {number} failed", "Cooling", ago=HOUR * (100 - number)) for number in range(1, 41)]))
        fine, bmc.left = bmc.answer, 0

        def slow(path, headers, body):
            if f"{IML}/" in path and path[-1].isdigit():
                bmc.left -= 1
                if bmc.left < 0:
                    raise TimeoutError("timed out")
            return fine(path, headers, body)

        bmc.answer = slow
        for wanted in (15, 30, 40):
            bmc.left = 15
            self.look(later=300)
            self.assertEqual(len(self.log()), wanted)

    def test_an_entry_that_cannot_be_read_now_is_not_forgotten(self):
        bmc = self.server(ilo5())
        self.look()
        bmc.places[IML]["Members"].append(at(f"{IML}/3"))
        bmc.places[f"{IML}/3"] = 503
        self.look(later=300)
        bmc.places[f"{IML}/3"] = hpe_log(3, "Fan 3 failed", "Cooling", ago=60)
        self.look(later=300)
        self.assertEqual(self.log()[0], ("bad", "fan", "Fan 3 failed"))

    def test_memory_of_another_maker_is_no_trouble(self):
        bmc = ilo5()
        for number, said in ((1, "NotAuthenticated"), (3, "DoesNotMatch")):
            bmc.places[f"{ONE}/Memory/proc1dimm{number}"]["Oem"]["Hpe"]["DIMMStatus"] = said
        self.assertEqual([level for _, level, _ in self.said(self.report(bmc), "memory")], ["note", "empty", "note"])


class OnPurpose(Asking):
    def set(self, bmc, volts, status):
        bmc.places[f"{BOX}/Power"]["PowerSupplies"][1].update(LineInputVoltage=volts, Status=status)

    def test_a_power_supply_that_lost_its_current(self):
        bmc = self.server(idrac9())
        self.set(bmc, 230, FINE)
        self.assertEqual(self.said(self.report(), "power")[1], ("PSU 2", "ok", ""))
        self.set(bmc, 0, FAILS)
        report = self.report(later=300)
        self.assertEqual(self.said(report, "power")[1], ("PSU 2", "warn", parts.NO_CURRENT))

    def test_the_spare_one_is_no_second_trouble(self):
        bmc = self.server(idrac9())
        self.set(bmc, 230, FINE)
        electric = bmc.places[f"{BOX}/Power"]
        electric["Redundancy"][0]["Status"] = FINE
        self.look()
        self.set(bmc, 0, FAILS)
        electric["Redundancy"][0]["Status"] = FAILS
        spare = self.report(later=300)["parts"]["power"][-1]
        self.assertEqual((spare["level"], spare["quiet"]), ("warn", True))

    def test_a_trouble_without_a_part(self):
        bmc = idrac10()
        bmc.places[f"{BOX}/Sensors/CPU1Temp"]["Reading"] = 50
        report = self.report(bmc)
        self.assertEqual(self.said(report, "other"), [(parts.WHOLE, "warn", parts.SOMEWHERE)])
        self.assertTrue(report["parts"]["other"][0]["quiet"])


    def test_a_storage_in_trouble(self):
        """The disks have a place of their own. But when no disk is to blame there, somebody has to hear what the board says."""
        bmc = self.server(idrac10())
        bmc.places[f"{BOX}/Sensors/CPU1Temp"]["Reading"] = 50
        for said, level in (("Critical", "bad"), ("Degraded", "warn")):
            bmc.places[HOME]["Oem"] = {"Dell": {"DellSystem": {"StorageRollupStatus": said}}}
            report = self.report(later=300)
            self.assertEqual((report["storage"], "other" in report["parts"]), (level, False))
            since, now = {}, 1e9
            self.assertIs(parts.with_storage(report, True, since, now), report, "a disk explains it")
            quiet = [parts.with_storage(report, explained, since, now + later)["parts"].get("other", [{}])[0].get("quiet") for explained, later in ((False, 0), (False, 600), (False, 900), (True, 1200), (False, 1800))]
            self.assertEqual(quiet, [True, True, None if level == "bad" else True, None, True], "for a while only one of the two may be late")
        self.assertNotIn("other", report["parts"])

    def test_the_way_of_that_trouble_to_the_people(self):
        from backend import d_aquila

        bays = [{"slot": 0, "state": "ok", "model": "m", "serial": "s", "why": "", "group": ""}]
        box = {"id": "node01/bmc/a", "host": "node01.example.org", "inside": True, "called": "node01", "name": "", "slots": bays, "source": "bmc"}
        trouble = {"server": "node01", "parts": {"other": [parts.make_part(parts.STORAGE, "bad", parts.NO_SUCH_DISK)]}}
        for changes, told in (({}, False), ({"state": "failed"}, True), ({"state": "rebuild"}, True), ({"state": "unknown", "lost": "gone"}, True), ({"state": "unknown"}, False)):
            bays[0].update({"state": "ok", "lost": ""}, **changes)
            with mock.patch.object(d_aquila, "disks_view", lambda: [box]), mock.patch.dict(d_aquila.DISKS_KNOWN, {"servers": {}}):
                self.assertEqual("node01" in d_aquila.disks_explain(d_aquila.disk_cells({})), told, changes)
        pools = [{"metric": {"__name__": name, "server": "node01", "pool": "md md0", "state": "short"}, "value": NOW} for name in ("d_aquila_disks_read_seconds", "d_aquila_disk_pool")]
        with mock.patch.object(d_aquila, "disks_view", list), mock.patch.dict(d_aquila.DISKS_KNOWN, {"servers": {"node01": pools}}), mock.patch.object(d_aquila.time, "time", lambda: NOW):
            self.assertEqual(d_aquila.disks_explain({}), {"node01"})
        key = f"part.failed:node01:other:{parts.STORAGE}"
        for there, reach, bad, good in ((trouble["parts"], "ok", [key], False), ({}, "ok", [], True), ({}, "silent", [], False)):
            with mock.patch.object(d_aquila, "parts_view", lambda: [{"name": "node01", "label": "node01", "reach": reach, "parts": there}]):
                found = d_aquila.look_at_parts()
            self.assertEqual(([one.key for one in found.bad], key in found.good), (bad, good))


class Logs(Asking):
    def lclog(self, bmc):
        return bmc.places[f"{IDRAC}/LogServices/Lclog/Entries"]["Members"]

    def test_only_what_is_new_is_added(self):
        bmc = self.server(idrac9())
        self.look()
        self.lclog(bmc).insert(0, dell_log(905, "TMP0118", "The system inlet temperature is greater than the upper warning threshold.", "Warning", 60))
        self.look(later=300)
        self.look(later=300)
        self.assertEqual(self.log()[0], ("warn", "temperature", "The system inlet temperature is greater than the upper warning threshold."))
        self.assertEqual(len(self.log()), 5)

    def test_a_cleared_log_loses_nothing(self):
        bmc = self.server(idrac9())
        self.look()
        self.lclog(bmc)[:] = [dell_log(1, "MEM0001", "Multi-bit memory errors detected on a memory device at location DIMM_A2.", "Critical", -200)]
        self.look(later=300)
        self.assertEqual(len(self.log()), 5)
        self.assertEqual(self.log()[0][:2], ("bad", "memory"))
        self.lclog(bmc)[:] = []
        self.look(later=300)
        self.lclog(bmc)[:] = [dell_log(1, "FAN0000", "Fan 1A RPM is less than the lower warning threshold.", "Warning", -500)]
        self.look(later=300)
        self.assertEqual(self.log()[0][:2], ("warn", "fan"))

    def test_pages_are_read_until_something_is_known(self):
        bmc = self.server(idrac9())
        entries = f"{IDRAC}/LogServices/Lclog/Entries"
        rows = [dell_log(number, "FAN0001", f"Fan {number} is slow.", "Warning", HOUR * (200 - number)) for number in range(120, 0, -1)]
        answer = bmc.answer

        def paged(path, headers, body):
            place, _, query = path.partition("?")
            if place != entries:
                return answer(path, headers, body)
            skip = int(query.partition("=")[2] or 0)
            following = {"Members@odata.nextLink": f"{entries}?$skip={skip + 50}"} if skip + 50 < len(rows) else {}
            return 200, {}, json.dumps({"Members": rows[skip:skip + 50], "Members@odata.count": len(rows), **following})

        bmc.answer = paged
        self.assertEqual(sum("Lclog/Entries" in path for path in self.paths()), 3)
        self.assertEqual(sum(entry["log"] == "Lclog" for entry in self.sources.book.entries()), 120)
        rows.insert(0, dell_log(121, "FAN0001", "Fan 121 is slow.", "Warning", 0))
        self.assertEqual(sum("Lclog/Entries" in path for path in self.paths(later=300)), 1)
        self.assertEqual(self.sources.book.entries()[0]["text"], "Fan 121 is slow.")

    def test_a_long_log_of_links_is_not_read_twice(self):
        self.server(ilo5([hpe_log(number, f"Fan {number} failed", "Cooling", ago=HOUR * (100 - number)) for number in range(1, 41)]))
        self.assertEqual(sum(path[-1].isdigit() and "/IML/Entries/" in path for path in self.paths()), 40)
        self.assertEqual(sum(path[-1].isdigit() and "/IML/Entries/" in path for path in self.paths(later=300)), 0)
        self.assertEqual(len(self.log()), 40)

    def test_a_wrong_clock_is_told(self):
        bmc = idrac9()
        bmc.places[IDRAC]["DateTime"] = is_now(-7200)
        self.assertEqual(self.report(bmc)["clock"], -7200)
        self.assertEqual({entry["doubt"] for entry in self.sources.book.entries()}, {"clock"})

    def test_what_is_written_by_a_clock_that_is_far_behind(self):
        """A board whose battery is empty begins in an old year. What it writes now belongs to now, and what it had written before nobody can tell."""
        text = "Fan 5A RPM is less than the lower critical threshold."
        for behind in (70 * DAY, 700 * DAY):
            with self.subTest(days=behind / DAY):
                self.setUp()
                bmc = self.server(idrac9())
                logs = {name: bmc.places[f"{IDRAC}/LogServices/{name}/Entries"]["Members"] for name in ("Sel", "Lclog")}
                logs["Sel"].append({"Message": "Fan 9 failed.", "Severity": "Critical", "Created": is_now(-10 * DAY - behind)})  # Without a number it is read at every look.
                bmc.places[IDRAC]["DateTime"] = is_now(-behind)
                self.look()
                before = self.log()
                for number, name in enumerate(logs, 9000):  # One event in both of its logs.
                    logs[name].insert(0, {"Id": str(number), "Created": is_now(200 - behind), "Message": text, "MessageId": "FAN0001", "Severity": "Critical"})
                for seconds in (300, 600, 900):
                    bmc.places[IDRAC]["DateTime"] = is_now(seconds - behind)
                    self.look(later=300)
                self.assertEqual([(entry["time"], entry["doubt"], entry["text"]) for entry in self.sources.book.entries(NOW)], [(NOW + 200, "clock", text)])
                self.assertEqual(len(self.log()), len(before) + 1)

    def test_what_comes_without_a_time_is_new_when_it_is_new(self):
        bmc = self.server(supermicro())
        self.look()
        bmc.places[SMC_LOG]["Members"].append(at(f"{SMC_LOG}/3"))
        bmc.places[f"{SMC_LOG}/3"] = {"Id": "3", "Created": "1970-01-01T00:00:12Z", "Message": "[FAN-0002] FAN1 lower critical", "Severity": "Critical"}
        self.look(later=300)
        newest = self.sources.book.entries()[0]
        self.assertEqual((newest["time"], newest["doubt"], newest["part"]), (NOW + 300, "seen", "fan"))

    def test_times(self):
        kst = timezone(timedelta(hours=9))
        for text, zone, wanted in (
            ("2026-12-24T09:00:00+09:00", UTC, (NOW, "")), ("2026-12-23T18:00:00-06:00", UTC, (NOW, "")), ("2026-12-24T00:00:00Z", kst, (NOW, "")), ("2026-12-24 09:00:00", kst, (NOW, "zone")), ("2026-12-24T09:00", kst, (NOW, "zone")),
            ("1970-01-01T00:00:00Z", UTC, (None, "none")), ("2026-02-31T00:00:00Z", UTC, (None, "none")), (None, UTC, (None, "none")), (17, UTC, (None, "none")),
        ):
            self.assertEqual(parts.when(text, zone), wanted, text)

    def test_the_log_does_not_grow_for_ever(self):
        book = parts.Book()
        entry = lambda number, level="info", ago=0: {"log": "Sel", "id": str(number), "time": NOW - ago, "doubt": "", "level": level, "part": "fan", "text": f"{number}", "code": "", "fixed": False, "todo": ""}
        book.note("node01", "Sel", [entry(1, ago=401 * DAY), *(entry(number, ago=number) for number in range(2, 1500))], (1,), NOW, False)
        self.assertEqual(len(book.log), parts.MOST_OF_ONE)
        for server in range(2, 9):
            book.note(f"node{server:02}", "Sel", [entry(number, "bad" if number == 999 else "info", number + server) for number in range(1000)], (1,), NOW, False)
        self.assertEqual(len(book.log), parts.MOST_ENTRIES)
        self.assertEqual(sum(row["level"] == "bad" for row in book.log), 7)


class Remembering(Asking):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.sources.book.keep_in(self.folder)
        self.write = lambda path, text: path.write_text(text, encoding="utf-8")

    def anew(self):
        book = parts.Book()
        book.keep_in(self.folder)
        return book

    def test_a_new_start_forgets_nothing(self):
        self.report(idrac9())
        book = self.sources.book
        book.take(self.sources.reports(), self.sources.servers())
        book.save(self.write)
        again = self.anew()
        self.assertEqual(again.entries(), book.entries())
        self.assertEqual(again.mark("node01", "Lclog"), (904,))
        self.assertEqual(again.reports["node01"]["tag"], "ABC1234")
        self.assertIn("power:PSU 1", again.good["node01"])
        self.assertNotIn("Tulip", "".join(path.read_text(encoding="utf-8") for path in self.folder.iterdir()))

    def test_nothing_new_is_not_written(self):
        self.report(idrac9())
        book, wrote = self.sources.book, mock.Mock()
        book.take(self.sources.reports(), self.sources.servers())
        book.save(wrote)
        self.assertEqual(wrote.call_count, 2)
        book.take(self.sources.reports(), self.sources.servers())
        book.save(wrote)
        self.assertEqual(wrote.call_count, 2)

    def test_a_broken_file_is_no_reason_to_stop(self):
        for text in ("", "{", "[1, 2]", '{"reports": 7, "marks": []}', '{"reports": {"a": 3}, "marks": {"a": 4}, "good": {"a": null}}'):
            with self.subTest(text=text):
                for name in ("parts.json", "parts-log.json"):
                    (self.folder / name).write_text(text, encoding="utf-8")
                book = self.anew()
                self.assertEqual((book.entries(), book.reports, book.since()), ([], {}, {}))


def sensor(metric, value, **labels):
    return {"metric": {"__name__": metric, "server": "gpu01", **labels}, "value": value}


class Sensors(unittest.TestCase):
    SERIES = [
        sensor("ipmi_bmc_info", 1, firmware_revision="1.03", manufacturer_id="Supermicro (10876)", system_firmware_version="N/A"), sensor("ipmi_chassis_power_state", 1), sensor("ipmi_dcmi_power_consumption_watts", 1450), sensor("ipmi_sel_logs_count", 12),
        sensor("ipmi_fan_speed_rpm", 0, id="65", name="FAN3"), sensor("ipmi_fan_speed_state", 2, id="65", name="FAN3"), sensor("ipmi_fan_speed_rpm", 9000, id="66", name="FAN4"), sensor("ipmi_fan_speed_state", 0, id="66", name="FAN4"),
        sensor("ipmi_temperature_celsius", 23, id="11", name="Inlet Temp"), sensor("ipmi_temperature_state", 0, id="11", name="Inlet Temp"), sensor("ipmi_temperature_celsius", None, id="12", name="CPU2 Temp"), sensor("ipmi_temperature_state", None, id="12", name="CPU2 Temp"),
        sensor("ipmi_voltage_volts", 3.1, id="51", name="VBAT"), sensor("ipmi_voltage_state", 0, id="51", name="VBAT"), sensor("ipmi_sensor_state", 2, id="200", name="PS2 Status", type="Power Supply"), sensor("ipmi_sensor_state", 1, id="170", name="Chassis Intru", type="Physical Security"),
    ]

    def test_what_they_say(self):
        report = parts.of_sensors(self.SERIES, NOW)["gpu01"]
        self.assertEqual([report[key] for key in ("source", "vendor", "bmc", "bios", "power", "watts", "entries")], ["sensors", "Supermicro", "1.03", "", "on", 1450, 12])
        self.assertEqual({kind: [(one["name"], one["level"], one["why"]) for one in several] for kind, several in parts.Book().calm("gpu01", report["parts"], NOW).items()}, {
            "fan": [("FAN3", "bad", parts.STOPPED), ("FAN4", "ok", "")], "temperature": [("Inlet Temp", "ok", "")], "battery": [("VBAT", "ok", "")],
            "power": [("PSU 2", "note", parts.BROKEN)], "intrusion": [("Chassis Intru", "note", parts.OPEN)],
        })

    def test_the_names_are_those_of_the_bmc(self):
        """Else one broken part would be two troubles as soon as its BMC falls silent."""
        for name, kind, wanted in (("PS2 Status", "Power Supply", "PSU 2"), ("Power Supply 1", "Power Supply", "PSU 1"), ("PS Redundancy", "Power Supply", "전원 예비"), ("Fan Redundancy", "Fan", "팬 예비"), ("Fan3A", "Fan", "Fan 3A")):
            report = parts.of_sensors([sensor("ipmi_sensor_state", 2, id="1", name=name, type=kind)], NOW)["gpu01"]
            [[part]] = report["parts"].values()
            self.assertEqual((part["name"], part.get("spare", False)), (wanted, "예비" in wanted))
        self.assertEqual(self.levels("Fan Redundancy", 2), "note")

    @staticmethod
    def levels(name, state):
        report = parts.of_sensors([sensor("ipmi_sensor_state", state, id="1", name=name, type="Fan")], NOW)["gpu01"]
        return parts.Book().calm("gpu01", report["parts"], NOW)["fan"][0]["level"]


class Counting(Asking):
    """What was told about the wrong part, or not at all."""

    def of(self, **changes):
        return self.report(idrac9(**changes), later=DAY)

    def test_power_supplies_that_count_from_0(self):
        """On these boards "PSU 1" is the healthy one beside it."""
        supplies = [{"MemberId": str(number), "Name": f"PSU{number}", "SerialNumber": f"PSUDUMMY{number}", "Status": FAILS if number == 0 else FINE} for number in range(3)]
        report = self.of(**{f"{BOX}/Power": {"PowerSupplies": supplies}})
        self.assertEqual([(one["name"], one["level"], one["serial"]) for one in report["parts"]["power"]], [("PSU 0", "bad", "PSUDUMMY0"), ("PSU 1", "ok", "PSUDUMMY1"), ("PSU 2", "ok", "PSUDUMMY2")])

    def test_limits_in_millivolts(self):
        silent = {"State": "Enabled"}
        volts = [
            {"Name": "12V", "ReadingVolts": 12160, "LowerThresholdCritical": 10173, "UpperThresholdCritical": 13261, "Status": silent}, {"Name": "VCORE", "ReadingVolts": 850, "LowerThresholdCritical": 500, "UpperThresholdCritical": 1520, "Status": silent},
            {"Name": "5V", "ReadingVolts": 0, "LowerThresholdCritical": 4250, "Status": silent}, {"Name": "PS1 Voltage", "ReadingVolts": 230, "UpperThresholdCritical": 264, "Status": silent}, {"Name": "3.3V", "ReadingVolts": 3.3, "UpperThresholdCritical": 65535, "Status": silent},
        ]
        report = self.of(**{f"{BOX}/Power": {"Voltages": volts}})
        self.assertEqual([[one.get(key) for key in ("name", "level", "volts", "low_bad", "high_bad")] for one in report["parts"]["voltage"]], [
            ["12V", "ok", 12.16, 10.173, 13.261], ["VCORE", "ok", 0.85, 0.5, 1.52], ["5V", "bad", 0.0, 4.25, None], ["PS1 Voltage", "ok", 230.0, None, 264.0], ["3.3V", "ok", 3.3, None, 65535.0]])

    def test_a_card_that_is_bad_in_one_of_two_lists(self):
        card = {"Id": "59-0", "Name": "GPU in slot 7", "Model": "NVIDIA A30", "SerialNumber": "GPUDUMMY1"}
        for status, level in ((FAILS, "bad"), (FINE, "ok"), ({}, "ok")):
            report = self.of(**{f"{BOX}/PCIeDevices/59-0": {**card, "Status": status}})
            self.assertEqual([one["level"] for one in report["parts"]["card"] if one.get("serial") == "GPUDUMMY1"], [level], status)

    def test_a_network_card_that_is_bad_although_its_ports_are_fine(self):
        for status, cards in ((FAILS, [("Broadcom", "bad")]), (WARNS, []), (FINE, [])):  # Port 2 has a warning as well, because no cable is in it.
            report = self.of(**{f"{BOX}/PCIeDevices/0-31": {"Id": "0-31", "Name": "Broadcom", "Model": "Broadcom Adv. Dual 25Gb Ethernet", "SerialNumber": "NICDUMMY1", "Status": status}})
            self.assertEqual([(one["name"], one["level"]) for one in report["parts"]["card"] if one.get("serial") == "NICDUMMY1"], cards)

    def test_the_top_speed_of_a_processor(self):
        self.assertEqual(parts.processor_of({"Id": "CPU1", "MaxSpeedMHz": 4000, "OperatingSpeedMHz": 2000})["mhz"], 4000)
        self.assertEqual(parts.processor_of({"Id": "CPU1", "OperatingSpeedMHz": 2000})["mhz"], 2000)


class Together(Asking):
    def one(self, others=None, **more):
        given = {"report": None, "sensors": None, "state": None, "entries": [], "disk": None, "now": NOW + self.now, "zone": UTC, **more}
        return parts.one_server({"name": "node01", "label": "", **(others or {})}, **given)

    def test_a_server_with_a_bmc(self):
        report = self.report(idrac9())
        server = self.one({"power": "on", "watts": 1}, report=report, state="ok", entries=self.sources.book.entries(), disk=parts.counted([{"name": "3", "level": "bad"}, {"name": "4", "level": "ok"}]))
        self.assertEqual([server[key] for key in ("source", "why", "level", "watts", "inlet", "hottest")], ["bmc", "", "bad", 412.0, 23.0, {"name": "CPU1 Temp", "celsius": 61.0}])
        self.assertEqual(server["kinds"]["fan"], {"level": "bad", "count": 2, "bad": 1, "warn": 0, "note": 0, "unknown": 0, "empty": 0, "names": ["Fan 3A", "팬 예비"]})
        self.assertEqual((server["bad"], server["warn"], server["note"]), (2, 1, 2))
        self.assertEqual([(one["kind"], one["name"], one["level"], one["why"]) for one in server["troubles"]], [("fan", "Fan 3A", "bad", server["parts"]["fan"][0]["why"]), ("memory", "DIMM A2", "warn", server["parts"]["memory"][0]["why"])])
        self.assertEqual(server["parts"]["fan"][0]["said"], "Fan 3A RPM is less than the lower critical threshold.")
        self.assertEqual(server["parts"]["memory"][0]["said"], "Correctable memory error rate exceeded for DIMM_A2.")
        self.assertNotIn("parts", parts.in_short(server))
        self.assertIn({"kind": "memory", "name": "DIMM A1", "model": "HMA84GR7DJR4N", "maker": "Hynix Semiconductor", "serial": "MEMDUMMY1", "firmware": ""}, parts.in_store(server)["numbered"])

    def test_a_broken_part_and_its_lost_spare_are_one_trouble(self):
        several = [{"name": "PSU 1", "level": "ok"}, {"name": "PSU 2", "level": "bad", "why": parts.BROKEN}, {"name": "전원 예비", "level": "warn", "why": "", "spare": True, "quiet": True}]
        cell = parts.counted(several)
        self.assertEqual([cell[key] for key in ("level", "count", "bad", "warn", "names")], ["bad", 2, 1, 0, ["PSU 2", "전원 예비"]])
        self.assertEqual([one["name"] for one in parts.troubled({"power": several})], ["PSU 2"])

    def test_what_was_never_fine_has_a_list_of_its_own(self):
        """It is no trouble, but no report may count it among what is fine."""
        report = self.report(idrac9())
        self.assertEqual((parts.noted(report["parts"]), parts.unused(report["parts"])), ([{"kind": "power", "name": "PSU 2", "why": parts.NO_CURRENT}], ["NIC.Integrated.1-2"]))
        spare = {"name": "전원 예비", "level": "note", "why": parts.NOT_SPARE, "spare": True}
        self.assertEqual([one["name"] for one in parts.noted({"power": [{"name": "PSU 1", "level": "ok", "why": ""}, spare]})], ["전원 예비"])  # Nothing else tells why there is none.
        book = self.sources.book
        book.servers = [self.one(report=report, state="ok")]
        with mock.patch.object(parts, "BOOK", book):
            self.assertEqual([(row["server"], row["part"], row["name"], row["level"]) for row in parts.never_fine()], [("node01", "power", "PSU 2", "note")])
            self.assertNotIn("PSU 2", [row["name"] for row in parts.health()])

    def test_more_broken_parts_than_anybody_reads(self):
        report = {**self.report(idrac9()), "parts": {"fan": [parts.make_part(f"Fan {number}", "bad" if number < 12 else "warn") for number in range(13)]}}
        server = self.one(report=report, state="ok")
        self.assertEqual((len(server["troubles"]), server["bad"], server["warn"]), (13, 12, 1))
        from backend import d_aquila
        with mock.patch.object(d_aquila, "PARTS", mock.Mock(last=1, take=lambda wait: [server])), mock.patch.object(d_aquila, "has_permission", lambda user, what: True):
            told, = d_aquila.get_parts(short=True)["troubles"]
        self.assertEqual((told["bad"], told["warn"], len(told["parts"])), (12, 1, 8))

    def test_the_sentence_belongs_to_the_right_part(self):
        entry = lambda text: {"level": "bad", "text": text}
        for name, kind, text, wanted in (
            ("DIMM A1", "memory", "Error at location DIMM_A12.", False), ("DIMM A1", "memory", "Error at location DIMM_A1.", True), ("PSU 2", "power", "The power input for power supply 2 is lost.", True), ("PSU 2", "power", "Power supply 22 failed", False), ("PSU 0", "power", "Power Supply 0 failed", True), ("CPU 1", "processor", "CPU 1 has an internal error", True),
        ):
            self.assertEqual(bool(parts.said_about({"name": name}, kind, [entry(text)])), wanted, text)

    def test_why_nothing_is_known(self):
        for state, others, wanted in ((None, {}, "none"), ("", {}, "first"), ("refused", {}, "refused"), ("silent", {}, "silent"), ("without", {}, "without"), (None, {"virtual": True}, "virtual")):
            server = self.one(others, state=state)
            self.assertEqual((server["reach"], server["why"], server["level"], server["source"]), (wanted, parts.WHY[wanted], "unknown", ""))

    def test_the_sensors_stand_in(self):
        sensors = parts.of_sensors(Sensors.SERIES, NOW)["gpu01"]
        sensors["parts"] = parts.Book().calm("gpu01", sensors["parts"], NOW)
        server = self.one({"vendor": "Supermicro", "model": "SYS-420GP-TNR", "bios": "1.9a"}, sensors=sensors, state="refused")
        self.assertEqual([server[key] for key in ("source", "why", "level", "model", "bios", "bmc", "watts")], ["sensors", parts.WHY["refused"], "bad", "SYS-420GP-TNR", "1.9a", "1.03", 1450])
        self.assertEqual(self.one({"vendor": "Dell Inc.", "serial": "ABC1234"}, sensors=sensors)["tag"], "ABC1234")

    def test_an_old_word_says_nothing_about_now(self):
        report = self.report(idrac9())
        self.now += 2 * HOUR
        server = self.one(report=report, state="silent")
        self.assertEqual((server["level"], server["old"], server["watts"], server["hottest"], server["tag"]), ("unknown", True, None, None, "ABC1234"))
        self.assertRegex(server["parts"]["fan"][0]["why"], "부터 새 소식 없음$")

    def test_the_report_gets_its_three_answers(self):
        report = self.report(idrac9())
        book = self.sources.book
        book.servers = [self.one(report=report, state="ok", entries=book.entries())]
        with mock.patch.object(parts, "BOOK", book):
            events, health, inventory = parts.events(NOW - DAY, NOW), parts.health(), parts.inventory()
        self.assertEqual([(event["part"], event["level"]) for event in events], [("memory", "warn"), ("power", "bad"), ("fan", "bad")])
        self.assertEqual(set(events[0]), {"time", "server", "level", "part", "text"})
        self.assertEqual([(row["server"], row["part"], row["name"], row["level"]) for row in health], [("node01", "fan", "Fan 3A", "bad"), ("node01", "memory", "DIMM A2", "warn")])
        self.assertEqual({key: inventory[0][key] for key in ("server", "vendor", "model", "tag", "bios", "bmc")}, {"server": "node01", "vendor": "Dell", "model": "PowerEdge R750", "tag": "ABC1234", "bios": "1.12.1", "bmc": "6.10.80.00"})
        self.assertEqual(inventory[0]["firmware"][0], {"name": "BIOS", "version": "1.12.1"})


class ForTheReport(unittest.TestCase):
    def test_what_the_report_is_told(self):
        from backend import d_aquila

        power = [{"name": "PSU 2", "level": "bad", "why": parts.BROKEN}, {"name": "전원 예비", "level": "warn", "why": "", "spare": True, "quiet": True}]
        empty = {**dict.fromkeys(("vendor", "model", "tag", "bios", "bmc"), ""), "parts": {}, "firmware": []}
        book = parts.Book()
        with mock.patch.object(parts, "BOOK", book):
            book.servers = [{**empty, "name": "login01"}]
            self.assertEqual(d_aquila.hardware_for_report(0, NOW), {}, "nobody can say anything, which is not the same as all fine")
            book.servers = [*book.servers, {**empty, "name": "gpu01", "parts": {"power": power}}]
            told = d_aquila.hardware_for_report(0, NOW)
        self.assertEqual((told["looked"], told["unknown"], told["events"]), (1, 1, []))
        self.assertEqual([row["name"] for row in told["health"]], ["PSU 2"], "the lost spare only follows from it")


class Alarms(unittest.TestCase):
    @staticmethod
    def judge(**part):
        return alerts.judge_parts([{"name": "gpu01", "label": "gpu01", "parts": {"fan": [{"name": "Fan 3A", "why": "", **part}]}}])

    def test_broken_and_weak(self):
        bad = self.judge(level="bad", why=parts.STOPPED, serial="ABC1").bad[0]
        self.assertEqual((bad.key, bad.title, bad.detail), ("part.failed:gpu01:fan:Fan 3A", "gpu01 부품 고장: Fan 3A", "멈춤 · 일련번호 ABC1"))
        weak = self.judge(level="warn", why=parts.TOO_SLOW)
        self.assertEqual((weak.bad[0].key, weak.good), ("part.failed:gpu01:fan:Fan 3A weak", {"part.failed:gpu01:fan:Fan 3A"}))

    def test_what_wakes_nobody_up(self):
        for part in ({"level": "ok"}, {"level": "note"}, {"level": "empty"}, {"level": "warn", "quiet": True}):
            found = self.judge(**part)
            self.assertEqual((found.bad, len(found.good)), ([], 2), part)
        self.assertEqual(self.judge(level="unknown"), alerts.Findings())


class Addresses(unittest.TestCase):
    """What the pages get. Nothing is asked over the network here."""

    @classmethod
    def setUpClass(cls):
        from backend import d_aquila

        cls.api = d_aquila

    def setUp(self):
        looking = Together("test_a_server_with_a_bmc")
        looking.setUp()
        self.addCleanup(looking.doCleanups)
        report = looking.report(idrac9())
        self.book = looking.sources.book
        self.server = looking.one(report=report, state="ok", entries=self.book.entries())
        self.may = {"ops.view", "admin.manage"}
        for thing, name, value in (
            (parts, "BOOK", self.book), (self.api, "PARTS", mock.Mock(last=1, take=lambda wait: [self.server])), (self.api, "BOARD_PARTS", looking.sources), (self.api, "part_boards", lambda: self.api.NO_BOARDS), (self.api, "has_permission", lambda user, what: what in self.may),
        ):
            patch = mock.patch.object(thing, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_all_in_short(self):
        answer = self.api.get_parts()
        json.dumps(answer, allow_nan=False)
        self.assertEqual((answer["ready"], answer["servers"][0]["tag"], answer["servers"][0]["kinds"]["memory"]["warn"]), (True, "ABC1234", 1))
        self.assertNotIn("numbered", answer["servers"][0])
        self.assertTrue(self.api.get_parts(inventory=True)["servers"][0]["numbered"])

    def test_the_numbers_of_the_disks_can_be_searched_too(self):
        bays = [{"slot": 3, "model": "MZ7L33T8", "serial": "DISKDUMMY1"}, {"slot": 4, "model": "", "serial": ""}]
        boxes = [
            {"id": "a", "host": "node01.example.org", "inside": True, "called": "node01", "slots": bays},
            {"id": "b", "host": "node01", "inside": False, "called": "node01 ME484", "slots": [{**bays[0], "serial": "DISKDUMMY2"}]},
            {"id": "c", "host": "", "inside": False, "called": "array1", "slots": bays},
        ]
        with mock.patch.object(self.api, "disks_view", lambda: boxes):
            numbered = self.api.get_parts(inventory=True)["servers"][0]["numbered"]
        self.assertEqual([(part["name"], part["serial"]) for part in numbered if part["kind"] == "disk"], [("3", "DISKDUMMY1"), ("node01 ME484 3", "DISKDUMMY2")])

    def test_two_groups_of_bays_that_begin_with_0(self):
        bay = lambda slot, state="ok", **more: {"slot": slot, "state": state, "model": "M", "serial": f"S{slot}", "why": "", **more}
        boxes = [
            {"id": "a", "host": "node01", "inside": True, "called": "node01", "slots": [bay(0), bay(1), bay(2, "empty"), bay(3, "unknown", model="", serial="")]},
            {"id": "b", "host": "node01", "inside": True, "called": "node01 BOSS.Slot.6-1", "slots": [bay(0, "failed"), bay(9, "failed", called="nvme9n1")]},
        ]
        with mock.patch.object(self.api, "disks_view", lambda: boxes):
            cell = self.api.disk_cells({})["node01"]
            self.assertEqual((cell["names"], cell["count"], cell["bad"]), (["BOSS.Slot.6-1 0", "nvme9n1"], 4, 2))
            for bay in boxes[0]["slots"] + boxes[1]["slots"]:
                bay.update(state="unknown", model="", serial="")
            self.assertEqual(self.api.disk_cells({}), {}, "nobody knows how many there are")

    def test_a_server_that_slurm_calls_otherwise(self):
        """The sensors and the program on the server know only its host name."""
        row = {"name": "c1", "kind": "slurm", "known_as": ["c1", "node001", "10.0.0.21"], "vendor": "", "model": "", "virtual": False, "serial": "", "versions": {}}
        fan = {"node001": {**parts.of_sensors([], NOW).get("node001", {}), "source": "sensors", "looked": NOW, "parts": {"fan": [parts.make_part("Fan 1A", "bad")]}}}
        nobody = mock.Mock(reports=list, servers=set, asked=dict)
        with mock.patch.object(self.api, "hardware_servers", lambda: [row]), mock.patch.object(self.api, "sensor_reports", lambda names: fan), mock.patch.object(self.api, "BOARD_PARTS", nobody), mock.patch.object(parts, "BOOK", parts.Book()), \
                mock.patch.object(self.api, "disk_cells", lambda labels: {"node001": parts.counted([{"name": "3", "level": "bad"}])}), mock.patch.object(self.api, "ASKED_PARTS", mock.Mock()), mock.patch.object(self.api, "hardware_names", dict):
            server, = self.api.read_parts()
        self.assertEqual((server["name"], server["source"], server["kinds"]["fan"]["bad"], server["kinds"]["disk"]["bad"]), ("c1", "sensors", 1, 1))
        self.assertEqual([problem.title for problem in alerts.judge_parts([server]).bad], ["c1 부품 고장: Fan 1A"])
        # Its board stands in bmc.conf under the host name.
        self.server.update(name="c1", asked_as="node01")
        self.assertEqual((self.api.get_parts_of("c1")["bmc_url"], len(self.api.get_parts_log(days=90, server="c1")["entries"]) > 0), ("https://10.0.0.11", True))

    def test_what_the_overview_asks_for(self):
        with mock.patch.object(self.api, "PARTS", mock.Mock(take=lambda wait: [self.server])):
            answer = self.api.get_parts(short=True)
        self.assertEqual([(server["name"], [one["name"] for one in server["parts"]]) for server in answer["troubles"]], [("node01", ["Fan 3A", "DIMM A2"])])
        self.assertEqual(answer["count"], sum(cell["count"] for kind, cell in self.server["kinds"].items() if kind != "disk"))
        with mock.patch.object(self.api, "PARTS", mock.Mock(take=lambda wait: None)):
            self.assertEqual(self.api.get_parts(short=True), {"count": 0, "troubles": [], "noted": 0, "gear": {"count": 0, "bad": 0, "warn": 0, "noted": 0, "unknown": False, "devices": []}, "links": False})

    def test_what_was_never_fine_is_not_counted_among_the_fine(self):
        """The page of the parts, the overview, the inspection and the big report."""
        answer = self.api.get_parts()
        self.assertEqual(answer["noted"], {"count": 1, "first": [("node01", "PSU 2")]})
        self.assertEqual(self.api.get_parts(short=True)["noted"], 1)
        row, = self.api.parts_to_inspect()
        self.assertEqual(([one["name"] for one in row["noted"]], row["unused"]), (["PSU 2"], ["NIC.Integrated.1-2"]))
        whole = [one for several in self.server["parts"].values() for one in several if one["level"] not in {"empty", "unknown"}]
        self.assertEqual(row["count"], sum(not one.get("spare") for one in whole) - 1)  # That there is no spare one is no part, and a port without a cable is as good as an empty slot.
        self.book.servers = [self.server]
        self.assertEqual([row["name"] for row in self.api.hardware_for_report(0, NOW)["noted"]], ["PSU 2"])

    def test_a_new_name_counts_at_once(self):
        layout = ({}, [], [], {"node01": "Big one"})
        with mock.patch.object(self.api, "rack_layout", lambda: layout):
            self.assertEqual([one["label"] for one in self.api.parts_view()], ["Big one"])
            self.assertEqual(self.api.get_parts(short=True)["troubles"][0]["label"], "Big one")
            layout[3].clear()
            self.assertEqual([one["label"] for one in self.api.parts_view()], ["node01"])

    def test_one_server(self):
        answer = self.api.get_parts_of("node01")
        self.assertEqual((answer["bmc_url"], len(answer["log"])), ("https://10.0.0.11", 4))
        self.may.discard("admin.manage")
        self.assertEqual(self.api.get_parts_of("node01")["bmc_url"], "")
        with self.assertRaises(self.api.HTTPException) as refused:
            self.api.get_parts_of("node99")
        self.assertEqual(refused.exception.status_code, 404)

    def test_the_log(self):
        self.assertEqual([entry["level"] for entry in self.api.get_parts_log()["entries"]], ["bad", "bad", "warn"])
        self.assertEqual(len(self.api.get_parts_log(days=100)["entries"]), 4)
        for days in (float("nan"), float("inf"), -3, 1e300):
            self.api.get_parts_log(days=days)
        self.assertEqual(self.api.get_parts_log(server="node02")["entries"], [])

    def test_only_for_those_who_look_after_the_servers(self):
        self.may.clear()
        for ask in (self.api.get_parts, lambda: self.api.get_parts_of("node01"), self.api.get_parts_log):
            with self.assertRaises(self.api.HTTPException) as refused:
                ask()
            self.assertEqual(refused.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
