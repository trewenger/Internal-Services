"""
Docstring for Common.clients.Intuiflow.IntuiflowSession
Purpose: 
-   This session class is used specifically for interaction with the Intuiflow Web Application API.
-   The class provides import, validate, and upload interaction methods. 
-   This Intuiflow API is still a work in progress, and will likely not function correctly at this time.
-   .env must be loaded in the script importing this client BEFORE importing this client.
"""

import os
import requests
import json
from urllib.parse import quote
from config import Config
# ------------------------------------------------------------ #
#                         Configs:
# ------------------------------------------------------------ #

INTUIFLOW_PROD_ADDRESS = Config.INTUIFLOW_PROD_ADDRESS
INTUIFLOW_PROD_TOKEN = Config.INTUIFLOW_PROD_TOKEN
INTUIFLOW_TEST_ADDRESS = Config.INTUIFLOW_TEST_ADDRESS
INTUIFLOW_TEST_TOKEN = Config.INTUIFLOW_TEST_TOKEN
INTUIFLOW_USE_TEST = Config.INTUIFLOW_USE_TEST

class ApiCallFailure(Exception):
    pass

# ------------------------------------------------------------ #
#                       POST Requests:
# ------------------------------------------------------------ #

def create_import(import_mode:str, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object: 
    """   """
    if import_mode != "Replace" and import_mode != "Update":
        raise Exception("The import mode must be either 'Replace' or 'Update'. ")

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/import"

    headers = {
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps({
        "Mode": import_mode,
        "Type": "Host",
        "Option": "None",
        "IgnoreSourceERP": "false"
    })

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def delete_import(import_id:int, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object: 
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/import/{import_id}"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.delete(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason}

def create_import_item(import_id:int, data:list, item_type:str, 
                       is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/import/{import_id}/item?type={item_type}"

    headers = {
        "Content-Type": "application/json",
        "api_key": token
    }

    # this is the file data from Fishbowl.
    payload = json.dumps(data)

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        response_data = None
        try:
            response_data = response.json()
        except Exception:
            ...

        raise ApiCallFailure(f"The API call failed with status: {response.status_code}. Reason: {response.reason}. Message: {response_data}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def validate_import(import_id:int, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/import/{import_id}/validate"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def run_import(import_id:int, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/import/{import_id}/run"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def committ_pending_orders(order_ids:list, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/planner/orders/pending"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps(order_ids)

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def post_wo_start_transaction(wo_id:int=None, operation_num:int=None, start_configs:dict={}, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  sends a start transaction to the specified Intuiflow WO ID for the specified Operation Sequence number (resource).  
         start configs have the format: {'Quantity': int, 'IsLastBatch':true/false, 'DoBackFill':bool (usually false), 'Notes':str}
    """
    if not wo_id or not operation_num or not start_configs:
        return {"status":400, "reason":"Missing required data.", "data":{}}

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/transactions/{operation_num}/start"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps(start_configs)

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def post_wo_complete_transaction(wo_id:int=None, operation_num:int=None, complete_configs:dict={}, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  sends a complete transaction to the specified Intuiflow WO ID for the specified Operation Sequence number (resource).  
         complete configs have the format: {'Quantity': int, 'IsLastBatch':true/false, 'DoBackFill':bool (usually false), 'Notes':str}
    """
    if not wo_id or not operation_num or not complete_configs:
        return {"status":400, "reason":"Missing required data.", "data":{}}

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/transactions/{operation_num}/complete"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps(complete_configs)

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def post_wo_receive_transaction(wo_id:int=None, operation_num:int=None, complete_configs:dict={}, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  sends a receive transaction to the specified Intuiflow WO ID for the specified Operation Sequence number (resource).  
         complete configs have the format: {'Quantity': int, 'IsLastBatch':true/false, 'DoBackFill':bool (usually false), 'Notes':str, "Reason": "string"}
    """
    if not wo_id or not operation_num or not complete_configs:
        return {"status":400, "reason":"Missing required data.", "data":{}}

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/transactions/{operation_num}/receive"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps(complete_configs)

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def post_wo_toggle_void_transaction(transaction_id:int=None, void:bool=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  sends a void transaction request to the specified Intuiflow WO ID for the specified Operation Sequence number (resource). 
         Set void = True to void the transaction, void=False will remove the void from the transaction. 
         Transaction ID is required.
    """
    if not transaction_id or void is None:
        return {"status":400, "reason":"Missing required data.", "data":{}}

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/transactions/void?void={void}"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    payload = json.dumps([transaction_id])

    response = requests.post(url=url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":{}}

def post_wo_transaction(wo_id:int=None, type:str=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  Sends a WO level transaction request to the specified Intuiflow WO ID for the specified type. 
         The wo type must be one of:  { Lock, Unlock, Release, Unrelease, PartialUnrelease, Hold, Unhold, Close, Reopen }. 
         wo ID is required.
    """
    if not wo_id or not type:
        return {"status":400, "reason":"Missing required data.", "data":{}}

    if type not in ['Lock', 'Unlock', 'Release', 'Unrelease', 'PartialUnrelease', 'Hold', 'Unhold', 'Close', 'Reopen']:
        return {"status":400, "reason":"Invalid transaction type.", "data":{}}

    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/{type}"

    headers = {
        "accept": "application/json",
        "Content-Type": "application/json",
        "api_key": token
    }

    response = requests.post(url=url, headers=headers)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

# ------------------------------------------------------------ #
#                       GET Requests:
# ------------------------------------------------------------ #

def get_pending_orders(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/planner/orders/pending"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_bom_info(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/data/billofmaterials"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_routing_info(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/data/routingitems"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_open_wo(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders?includeClosed=false&withRoot=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_released_orders(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """ Every open, released scheduling order (raw rows). One call for all orders. """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders?released=true&includeClosed=false&withRoot=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json() or []}


def build_wo_detail(order_row:dict, parts:list, rope_items:list) -> dict:
    """ The WO detail dict returned by get_wo_detail_by_num, built from an order row, the parts list and
        that order's rope items. Shared by the single-order and bulk lookups so both return the same shape. """
    x = order_row
    detail = {
        "Id": x.get("Id"),
        "Revision": x.get("Revision"),
        "IsInProgress": x.get("IsInProgress"),
        "Location": x.get("Location"),
        "OrderDate": x.get("OrderDate"),
        "OrderNumber": x.get("OrderNumber"),
        "OrderQuantity": x.get("OrderQuantity"),
        "PartNumber": x.get("PartNumber"),
        "PromiseDate": x.get("PromiseDate"),
        "RoutingName": x.get("RoutingName"),
        "BatchSize": x.get("UserDefined1"),
        "NumberOfBatches": x.get("UserDefined2"),
        "RawMaterialType": x.get("UserDefined3")
    }

    # Attach the part info by part number:
    for part in parts or []:
        if part.get("PartNumber") == detail.get("PartNumber"):
            detail["PartDescription"] = part.get("Description")
            break           # break early, there should only be 1 match

    # attach the routing info:
    routing_simplified = []
    buffered_ops = []
    for i in rope_items or []:
        # buffered resources (incl. the completion resource) and their buffer receive dates,
        # used to decide whether a receive needs a late reason code.
        op = i.get("OperationSequenceNumber")
        buffer_rec_date = i.get("ScheduledReceiptAtBuffer")
        routing_simplified.append((op, i.get("ResourceName")))
        if buffer_rec_date is not None:
            buffered_ops.append({"OperationSequenceNumber": op, "ScheduledReceiptAtBuffer": buffer_rec_date})

    detail["Routing"] = sorted(routing_simplified, key=lambda z: z[0])
    detail["BufferedOps"] = buffered_ops
    return detail


def get_wo_detail_by_num(wo_num:str="", is_test_environment:bool=INTUIFLOW_USE_TEST):
    """ Returns open and released Intuiflow WO details from the supplied WO number ({} if not open/released). """
    resp = get_released_orders(is_test_environment)
    matched_wo_detail = {}
    for x in resp["data"]:
        if x.get("OrderNumber") == wo_num:
            all_parts = get_part(is_test_environment).get("data")
            routing_info = get_rope_items_by_order_id(x.get("Id"), is_test_environment).get("data")
            matched_wo_detail = build_wo_detail(x, all_parts, routing_info)
            break

    return {"status":resp["status"], "reason":resp["reason"], "data":matched_wo_detail}


def get_wo_details_by_nums(wo_nums, parts:list=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """ Bulk version of get_wo_detail_by_num: details for many WO numbers from ONE released-orders call,
        ONE open-rope-items call (all locations) and one parts call (skipped when `parts` is passed in).
        data = {wo_num: detail, or {} when the order is not open/released}. Same detail shape as
        get_wo_detail_by_num (verified: bulk rope items match the per-order call for every open order).
        An order with no rows in the bulk rope items falls back to the per-order call. """
    wanted = set(wo_nums or [])
    resp = get_released_orders(is_test_environment)
    rows = {x.get("OrderNumber"): x for x in resp["data"] if x.get("OrderNumber") in wanted}
    details = {n: {} for n in wanted}
    if rows:
        if parts is None:
            parts = get_part(is_test_environment).get("data")
        rope = get_open_rope_items(None, is_test_environment).get("data") or []
        by_order = {}
        for r in rope:
            by_order.setdefault(r.get("SchedulingOrderId"), []).append(r)
        for num, x in rows.items():
            items = by_order.get(x.get("Id"))
            if not items:
                items = get_rope_items_by_order_id(x.get("Id"), is_test_environment).get("data")
            details[num] = build_wo_detail(x, parts, items)
    return {"status":resp["status"], "reason":resp["reason"], "data":details}


def get_wo_transactions(wo_id:int=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  gets WO transactions for the specified Intuiflow WO by WO ID """
    if not wo_id:
        return {"status":400, "reason":"No WO ID was supplied. Unable to lookup.", "data":{}}
    
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/transactions?withRoot=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")

    response_json = response.json()
    # Compared case-insensitively: Intuiflow returns "Receive quantity" (lowercase q).
    valid_transaction_types = {"start quantity", "complete quantity", "receive quantity"}
    transactions = [x for x in response_json
                    if str(x.get("EntryType") or "").strip().lower() in valid_transaction_types
                    and not x.get("Voided")] or []
    
    return {"status":response.status_code, "reason":response.reason, "data":transactions}
    

def get_open_rope_items(location:str=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    location_param = f"&location={quote(location)}" if location else ""
    url = f"{base_url}/api/v2/scheduling/orders/ropeitems?withRoot=false{location_param}"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}


def get_rope_items_by_order_id(wo_id:int=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  retrieves only rope items (resources/routing) from the specified Intuiflow WO ID  """
    if not wo_id:
        return {"status":400, "reason":"Missing WO ID", "data":[]}
    
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders/{wo_id}/ropeitems?withRoot=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}


def get_bom_names(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/data/supplyorders?raw=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_closed_wo(closed_after:str, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """  date must be mm-dd-yyyy, returns orders closed after the date.  """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/scheduling/orders?includeClosed=true&closedAfter={closed_after}&withRoot=false"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_resources(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/data/resources"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_part(is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    url = f"{base_url}/api/v2/data/parts"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}

def get_closed_rope_items(closed_after:str, location:str=None, is_test_environment:bool=INTUIFLOW_USE_TEST) -> object:
    """   """
    base_url = INTUIFLOW_TEST_ADDRESS if is_test_environment else INTUIFLOW_PROD_ADDRESS
    token = INTUIFLOW_TEST_TOKEN if is_test_environment else INTUIFLOW_PROD_TOKEN
    location_param = f"&location={quote(location)}" if location else ""
    url = f"{base_url}/api/v2/scheduling/orders/ropeitems?includeClosed=true&closedAfter={closed_after}&withRoot=false{location_param}"

    headers = {
        "api_key": token
    }

    payload = {}

    response = requests.request("GET", url, headers=headers, data=payload)
    if not response.status_code or int(response.status_code) > 204 or int(response.status_code) < 200:
        raise ApiCallFailure(f"The API call failed with status: {response.status_code}")
    return {"status":response.status_code, "reason":response.reason, "data":response.json()}
