from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from messy_fediverse.controller import Replies, save_activity, fediverse_factory
from messy_fediverse.models import Activity
from messy_fediverse.middleware import FrozenRequest, VerifySignature
from django.conf import settings
from django.contrib.sites.models import Site
from django.test import RequestFactory
import asyncio
from asgiref.sync import sync_to_async
from time import sleep
from datetime import datetime
import os
from urllib.parse import urlparse
import traceback
# import tracemalloc

class Command(BaseCommand):
    help = 'Worker process'
    _done = False
    _request = None
    _pid = 0
    _limit = 100
    
    def add_arguments(self, parser):
        # Optional string argument
        parser.add_argument(
            '--domain',
            type=str,
            help='Actor domain'
        )
        
        parser.add_argument(
            '--uri',
            type=str,
            help='Process specific activity of given URI'
        )
        
        parser.add_argument(
            '--sleep',
            type=int,
            help='Wait seconds between requests'
        )
        
        parser.add_argument(
            '--debug',
            action='store_true',
            help='Run in debug mode (more verbose messages)'
        )
        
    
    def handle(self, *args, **options):
        self._pid = os.getpid()
        url = None
        site = None
        ## For debugging forgotten to await.
        # tracemalloc.start()
        
        if options['debug']:
            settings.DEBUG = True
        
        ## Switching urlconf based on domain
        if options['domain']:
            if hasattr(settings, 'HOSTS_URLCONF'):
                urlconf = settings.HOSTS_URLCONF.get(options['domain'], None)
                if urlconf:
                    settings.ROOT_URLCONF = urlconf
            
            site = Site.objects.get(domain=options['domain'])
        
        request_factory = RequestFactory()
        self._request = request_factory.get('/social/interact/', secure=True)
        self._request.worker_pid = self._pid
        self._request.site = site
        
        return asyncio.run(self.ahandle(**options))
    
    async def ahandle(self, *args, **options):
        last_id = 0
        found = False
        
        while not self._done:
            result = None
            
            if options['uri']:
                ## No infinite loop in this case
                self._done = True
                await (
                    Activity.objects
                        .filter(processing_status=0, object_uri=options['uri'])
                        .aupdate(processing_status=self._pid)
                )
                qs = Activity.objects.filter(processing_status=self._pid, object_uri=options['uri'])
            else:
                ## Last ID used for optimization
                ## so that we don't scan the whole table
                ## on every cycle.
                if not last_id:
                    self.stderr.write(
                        self.style.SUCCESS(f"INFO: Starting the worker...")
                    )
                    
                    last_id = (
                        await Activity.objects
                            .filter(processing_status=0)
                            .order_by('pk')
                            .values_list('pk', flat=True)
                            .afirst() or 0
                    )
                    if not last_id:
                        last_id = (
                            await Activity.objects
                            .order_by('-pk')
                            .values_list('pk', flat=True)
                            .afirst() or 0
                        )
                    last_id = max(1, last_id - self._limit * 10)
                
                ## Marking these items for processing
                target_ids = (
                    Activity.objects
                        .filter(processing_status=0, pk__gte=last_id)
                        .order_by('pk')
                        .values_list('pk', flat=True)[:self._limit]
                )
                target_ids = [pk async for pk in target_ids]
                await (
                    Activity.objects
                        .filter(processing_status=0, pk__in=target_ids)
                        .aupdate(processing_status=self._pid)
                )
                
                ## Picking tasks for processing
                qs = (
                    Activity.objects
                        .filter(
                            processing_status=self._pid,
                            pk__gte=last_id
                        )
                        .order_by('pk')
                )
            
            processed_ids = []
            found = False
            async for activity in qs:
                found = True
                processed_ids.append(activity.id)
                
                self.stderr.write(
                    self.style.SUCCESS(f"DEBUG: Processing: #{activity.pk} {activity}")
                )
                self.stderr.flush()
                
                activity_dict = activity.get_dict()
                if '_request_meta' in activity_dict and type(activity_dict['_request_meta']) is dict:
                    original_request = await FrozenRequest.from_dict(activity_dict['_request_meta']).ato_request()
                    original_request.worker_pid = self._pid
                else:
                    ## Fallback but probably will fail due to request.get_host()
                    original_request = self._request
                
                ## If is outgoing
                if not activity.incoming:
                    try:
                        result = await self.federate(original_request, activity)
                        self.stderr.write(
                            self.style.SUCCESS(f"DEBUG: Federated activity: {result}")
                        )
                    except BaseException as e:
                        self.stderr.write(
                            self.style.ERROR(f"Federating failed: #{activity.pk} {activity}: {e}")
                        )
                        if self.isSqlLostException(e):
                            ## Got exception
                            ## 'Lost connection to MySQL server during query'
                            ## Will retry in next iteration
                            await sync_to_async(close_old_connections)()
                            continue
                        else:
                            # raise
                            trace_text = traceback.format_exc()
                            self.stderr.write(
                                self.style.ERROR(f"TRACE: \n{trace_text}")
                            )
                
                ## Is incoming activity and pending request
                if activity.incoming and activity.activity_type == 'PRQ':
                    ## If pending signature verification
                    if not activity_dict.get('_verified') or activity_dict.get('_verified') == 'pending':
                        try:
                            verified = await VerifySignature.verify(original_request)
                        except BaseException as e:
                            verified = False
                            self.stderr.write(
                                self.style.ERROR(f"ERROR: failed to verify signature for #{activity.pk}: {e}")
                            )
                        
                        if verified:
                            activity.activity_data['_verified'] = 'signature'
                            # activity.activity_type = activity_dict.get('_originalActivityType', '')
                            activity_dict['type'] = activity_dict.get('_originalActivityType', '')
                            ## Postprocess
                            await save_activity(original_request, activity_dict, 'worker.verified')
                        else:
                            activity.activity_type = 'INV'
                            activity.activity_data['_verified'] = 'fail'
                            await activity.asave()
                
                self.stderr.flush()
                
                if activity.activity_type in ('CRE', 'UPD', 'ANN', 'LKE'):
                    try:
                        ## Thread fetcher to be moved into separate worker
                        result = await Replies.fetch_parents(original_request, activity.object_uri)
                        if (
                            type(result) is dict
                            and 'root' in result
                            and type(result['root']) is dict
                            and 'object' in result['root']
                            and type(result['root']['object']) is dict
                            and 'id' in result['root']['object']
                        ):
                            result = result['root']['object']['id']
                            self.stderr.write(
                                self.style.SUCCESS(f"DEBUG: Fetched root: {result}")
                            )
                        else:
                            self.stderr.write(
                                self.style.WARNING(f"ERROR: couldn't fetch root for: {activity.object_uri}")
                            )
                    
                    except BaseException as e:
                        self.stderr.write(
                            self.style.ERROR(f"ERROR: Fetching root failed: #{activity.pk} {activity}: {e}")
                        )
                        if self.isSqlLostException(e):
                            ## Got exception
                            ## 'Lost connection to MySQL server during query'
                            ## Will retry in next iteration
                            await sync_to_async(close_old_connections)()
                            continue
                        else:
                            # raise
                            trace_text = traceback.format_exc()
                            self.stderr.write(
                                self.style.ERROR(f"TRACE: \n{trace_text}")
                            )
                
                is_done = True
                
                ## If is outgoing
                if not activity.incoming:
                    # activity.refresh_from_db()
                    ## Until django 5.1 it requires sync_to_async,
                    ## so using aget instead.
                    activity = await Activity.objects.aget(pk=activity.pk)
                    activity_dict = activity.get_dict()
                    is_done = not self.isFederatingNeeded(activity_dict)
                    if not is_done:
                        self.stderr.write(
                            self.style.WARNING(f"Will retry activity: #{activity.pk} {activity}")
                        )
                
                if is_done:
                    ## Processing done
                    await Activity.objects.filter(pk=activity.pk).aupdate(processing_status=-self._pid)
                    self.stderr.write(
                        self.style.SUCCESS(f"Done activity: #{activity.pk} {activity}")
                    )
                
                self.stderr.flush()
                
                if options['sleep']:
                    await asyncio.sleep(options['sleep'])
            
            if len(processed_ids):
                last_id = min(processed_ids)
                self.stderr.write(
                    self.style.SUCCESS(f"INFO: done tasks number {len(processed_ids)} from {last_id} to {max(processed_ids)}")
                )
                last_id = max(1, last_id - self._limit * 10)
            
            await asyncio.sleep((options['sleep'] or 1) + 1)
    
    async def federate(self, request, activity):
        '''Federate job function.
        request: django request object.
        activity: models.Activity instance.# activity.disabled = False
        '''
        now = datetime.now()
        activity_dict = activity.get_dict()
        activity_ts = datetime.fromisoformat(
            activity_dict.get('published', '1970-01-01').replace('Z', '')
        )
        
        if not self.isFederatingNeeded(activity_dict):
            ## Already federated or too old
            self.stderr.write(
                self.style.SUCCESS(f"DEBUG: NOT federating: #{activity.pk} {activity}")
            )
            return None
        
        actor = fediverse_factory(request)
        activity_dict = await actor.prepare_activity(activity_dict)
        activity_dict = await actor.federate(activity_dict)
        return await save_activity(request, activity_dict, 'worker.federate')
    
    @staticmethod
    def isSqlLostException(exception):
        '''Checks if exception is for 'lost connection'.
        exception: exception object.'''
        
        if hasattr(exception, 'args') and len(exception.args) and exception.args[0] == 2013:
            return True
        return False
    
    @staticmethod
    def isFederatingNeeded(activity_dict):
        '''Check if should retry to federate
        activity_dict: dict'''
        if (
            '_requestAttempt' not in activity_dict
            or (
                ## There are failed requests and not all attempts done
                activity_dict['_requestAttempt'] < 3
                and len(activity_dict.get('_failedRequests', {}))
            )
        ):
            return True
        
        return False
